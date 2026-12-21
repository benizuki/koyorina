"""Gemini API / Vertex AI のコード生成。道具の実行と履歴はこのターン内で管理する。"""
import asyncio
import inspect
from pathlib import Path

from google.genai import types

from backend.domain import attachments
from backend.domain.generation import conventions, generation_prompt, instruction_prompt
from backend.domain.generation_progress import safe_report
from backend.worker import gemini_agent, usage_meter


def usage_of(metadata) -> dict:
    names = {"input_tokens": "prompt_token_count", "output_tokens": "candidates_token_count",
             "cached_tokens": "cached_content_token_count", "total_tokens": "total_token_count"}
    return {target: value for target, source in names.items()
            if isinstance(value := getattr(metadata, source, None), int) and value >= 0}


async def invoke(call, tools):
    tool = tools.get(call.name)
    args = call.args or {}
    if (not tool or set(args) != set(inspect.signature(tool).parameters)
            or not all(isinstance(value, str) for value in args.values())):
        return {"status": "rejected", "reason": "Unknown tool or invalid arguments."}
    result = tool(**args)
    return await result if inspect.isawaitable(result) else result


async def generate(client, model, contents, config):
    # 一時障害では同じリクエストだけを再試行する。実行済みの道具は繰り返さない。
    delays = gemini_agent.SERVER_RETRY_DELAYS
    for attempt in range(len(delays) + 1):
        try:
            return await client.models.generate_content(model=model, contents=contents, config=config)
        except Exception as exc:
            if gemini_agent.quota_error(exc):
                raise gemini_agent.QuotaExceeded("Gemini API quota exhausted") from exc
            if not gemini_agent.server_error(exc):
                raise
            if attempt == len(delays):
                raise gemini_agent.ProviderUnavailable("Gemini API temporarily unavailable") from exc
            await asyncio.sleep(delays[attempt])


async def gemini_turn(workspace: Path, model: str, specification, instruction, progress,
                      thinking_level="", notes="", text=None, installer=None, *, job_id=None) -> dict:
    workspace = workspace.resolve(strict=True)
    prompt = text if text is not None else (
        (instruction_prompt(instruction, specification) if instruction else generation_prompt(specification)) + notes)
    parts = [types.Part.from_text(text=prompt)]
    for path in attachments.documents(workspace, job_id):
        parts.append(types.Part.from_bytes(data=path.read_bytes(), mime_type=attachments.media_type(path)))
    contents = [types.Content(role="user", parts=parts)]
    tools = {tool.__name__: tool for tool in gemini_agent.sdk_tools(workspace, progress, installer)}
    config = types.GenerateContentConfig(
        system_instruction=conventions(with_skills=False) + (
            "\nUse the provided tools to create and edit files using project-relative paths. "
            "You cannot run commands. Call check_files before finishing and fix every problem."),
        tools=list(tools.values()),
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        thinking_config=types.ThinkingConfig(thinking_level=thinking_level.upper()) if thinking_level else None)
    progress.record("status", f"生成を開始しました（{model}）。Geminiの応答を待っています。")
    totals = {}
    async with asyncio.timeout(1800), gemini_agent.configured_client().aio as client:
        for _ in range(128):
            response = await generate(client, model, contents, config)
            usage = usage_of(response.usage_metadata)
            usage_meter.charge(usage)
            for key, value in usage.items():
                totals[key] = totals.get(key, 0) + value
            candidate = response.candidates[0] if response.candidates else None
            if not candidate or not candidate.content or not candidate.content.parts:
                raise RuntimeError("Geminiから生成結果を取得できませんでした。")
            if candidate.finish_reason not in (None, types.FinishReason.STOP):
                raise RuntimeError(f"Geminiの応答が途中で終了しました（{candidate.finish_reason.value}）。")
            # 署名付きの思考パートを含む元の応答をそのまま次の呼び出しに渡す。
            contents.append(candidate.content)
            replies = []
            for part in candidate.content.parts:
                if part.text and not part.thought and (report := safe_report(part.text)):
                    progress.record("codex", report, response=True, key="gemini-say")
                if call := part.function_call:
                    result = await invoke(call, tools)
                    replies.append(types.Part(function_response=types.FunctionResponse(
                        name=call.name, id=call.id, response=result)))
            if not replies:
                return totals
            contents.append(types.Content(role="user", parts=replies))
    raise RuntimeError("Geminiのツール呼び出し回数が上限に達しました。")
