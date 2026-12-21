"""Gemini API / Vertex AI のコード生成。道具の実行と履歴はこのターン内で管理する。"""
import asyncio
import inspect
from pathlib import Path

import httpx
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


IDLE_SECONDS = 180
TOOL_LABELS = {
    "write_file": "ファイルを書き込み中",
    "read_file": "ファイルを確認中",
    "list_files": "ファイル一覧を確認中",
    "check_files": "ファイル構成と構文を検査中",
    "app_forge_install_dependencies": "依存パッケージをインストール中",
}


async def receive(client, model, contents, config, progress, step, totals):
    # 途中で切れた応答のツールを実行しない。署名を含む各パートは順番どおり保持する。
    parts = []
    finish = None
    usage = {}
    received = progress.data["response_bytes"]
    loop = asyncio.get_running_loop()
    next_update = 0
    progress.record("status", f"Geminiの応答待ち（{step}回目）", key="gemini-stream", state="running")
    try:
        async with asyncio.timeout(IDLE_SECONDS) as idle:
            stream = await client.models.generate_content_stream(model=model, contents=contents, config=config)
            async for chunk in stream:
                now = loop.time()
                idle.reschedule(now + IDLE_SECONDS)
                usage.update(usage_of(chunk.usage_metadata))
                received += len(chunk.model_dump_json(exclude_none=True, exclude={"sdk_http_response"}).encode())
                if chunk.candidates:
                    candidate = chunk.candidates[0]
                    finish = candidate.finish_reason or finish
                    if candidate.content:
                        parts.extend(candidate.content.parts or [])
                if now >= next_update:
                    progress.record("status", f"Geminiの応答を受信中（{step}回目）", key="gemini-stream",
                                    state="running", response=True, response_bytes=received)
                    next_update = now + 2
    finally:
        # ストリームの使用量は累積値。再試行があっても各リクエストで一度だけ加算する。
        usage_meter.charge(usage)
        for key, value in usage.items():
            totals[key] = totals.get(key, 0) + value
    if received > progress.data["response_bytes"]:
        progress.record("status", f"Geminiの応答を受信中（{step}回目）", key="gemini-stream",
                        state="running", response=True, response_bytes=received)
    if finish is None:
        raise ConnectionError("Geminiの応答が完了前に途切れました。")
    if finish != types.FinishReason.STOP or not parts:
        raise RuntimeError(f"Geminiの応答を完了できませんでした（{finish.value}）。")
    return types.Content(role="model", parts=parts)


async def generate(client, model, contents, config, progress, step, totals):
    delays = gemini_agent.SERVER_RETRY_DELAYS
    for attempt in range(len(delays) + 1):
        try:
            return await receive(client, model, contents, config, progress, step, totals)
        except (TimeoutError, ConnectionError, httpx.TransportError) as exc:
            reason = (f"Geminiから{IDLE_SECONDS}秒間応答がありません" if isinstance(exc, TimeoutError)
                      else "Geminiとの通信が途切れました")
            if attempt or not delays:
                progress.record("error", reason + "。再試行を終了します。")
                if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
                    raise TimeoutError(reason) from exc
                raise gemini_agent.ProviderUnavailable(reason) from exc
        except Exception as exc:
            if gemini_agent.quota_error(exc):
                raise gemini_agent.QuotaExceeded("Gemini API quota exhausted") from exc
            if not gemini_agent.server_error(exc):
                raise
            if attempt == len(delays):
                raise gemini_agent.ProviderUnavailable("Gemini API temporarily unavailable") from exc
            reason = "Geminiが混雑しています"
        progress.record("status", f"{reason}。{delays[attempt]}秒後に再試行します。",
                        key="gemini-stream", state="running")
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
            "Work in small batches of files. Do not repeat tool calls whose results you already have. "
            "You cannot run commands. Call check_files before finishing and fix every problem."),
        tools=list(tools.values()),
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        thinking_config=types.ThinkingConfig(thinking_level=thinking_level.upper()) if thinking_level else None)
    progress.record("status", f"生成を開始しました（{model}）。Geminiの応答を待っています。")
    totals = {}
    previous = None
    repeats = 0
    try:
        async with asyncio.timeout(1800), gemini_agent.configured_client().aio as client:
            for step in range(1, 129):
                content = await generate(client, model, contents, config, progress, step, totals)
                contents.append(content)
                # 断片ごとに表示すると、分割された秘密情報を伏せられない。
                text = "".join(part.text for part in content.parts if part.text and not part.thought)
                if report := safe_report(text):
                    progress.record("codex", report, key="gemini-say")
                calls = [part.function_call for part in content.parts if part.function_call]
                if not calls:
                    progress.record("status", "Geminiの応答を受信しました。", key="gemini-stream", state="done")
                    return totals
                batch = [(call.name, call.args) for call in calls]
                repeats = repeats + 1 if batch == previous else 1
                previous = batch
                if repeats >= 3:
                    progress.record("error", "Geminiが同じ操作を3回連続で要求したため停止しました。")
                    raise RuntimeError("Repeated Gemini tool calls")
                replies = []
                for index, call in enumerate(calls, 1):
                    label = TOOL_LABELS.get(call.name, "操作を確認中")
                    progress.record("status", f"Gemini（{step}回目）{label}（{index}/{len(calls)}）",
                                    key="gemini-stream", state="running")
                    result = await invoke(call, tools)
                    replies.append(types.Part(function_response=types.FunctionResponse(
                        name=call.name, id=call.id, response=result)))
                contents.append(types.Content(role="user", parts=replies))
        raise RuntimeError("Geminiのツール呼び出し回数が上限に達しました。")
    except (Exception, asyncio.CancelledError):
        progress.record("status", "Geminiの生成を中断しました。", key="gemini-stream", state="failed")
        raise
