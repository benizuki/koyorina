"""Gemini API / Vertex AI のコード生成。道具の実行と履歴はこのターン内で管理する。"""
import asyncio
import errno
import inspect
import logging
from pathlib import Path

import httpx
from google.genai import types

from backend.domain import attachments
from backend.domain.generation import (PLATFORM_CHECKS_NOTE, conventions, generation_prompt, instruction_prompt,
                                       skill_tool_section)
from backend.domain.generation_progress import safe_report
from backend.worker import gemini_agent, usage_meter

logger = logging.getLogger("uvicorn.error")
# 保存先そのものの障害。モデルには直せないので、生成を止めて知らせる。
STORAGE_ERRORS = {errno.ENOSPC, errno.EDQUOT, errno.EROFS, errno.EIO}


def usage_of(metadata) -> dict:
    names = {"input_tokens": "prompt_token_count", "output_tokens": "candidates_token_count",
             "cached_tokens": "cached_content_token_count", "total_tokens": "total_token_count"}
    counts = {target: value for target, source in names.items()
              if isinstance(value := getattr(metadata, source, None), int) and value >= 0}
    # 思考の分は candidates に入らないが、出力として課金される。
    thoughts = getattr(metadata, "thoughts_token_count", None)
    if isinstance(thoughts, int) and thoughts > 0:
        counts["output_tokens"] = counts.get("output_tokens", 0) + thoughts
    return counts


async def invoke(call, tools):
    tool = tools.get(call.name)
    args = call.args or {}
    if (not tool or set(args) != set(inspect.signature(tool).parameters)
            or not all(isinstance(value, str) for value in args.values())):
        return {"status": "rejected", "reason": "Unknown tool or invalid arguments."}
    try:
        result = tool(**args)
        return await result if inspect.isawaitable(result) else result
    except Exception as exc:
        if isinstance(exc, OSError) and exc.errno in STORAGE_ERRORS:
            raise
        # 1回の操作の失敗で、書けたファイルごと生成を捨てない。内部のパスを含みうる本文は渡さない。
        logger.warning("gemini_tool_failed tool=%s exception=%s", call.name, type(exc).__name__)
        return {"status": "rejected", "reason": f"The tool failed ({type(exc).__name__}). Try a different approach."}


# 返答を始める前に数分考えることがある。最初の断片までは長く待ち、その後の途切れは短く見切る。
FIRST_RESPONSE_SECONDS = 600
IDLE_SECONDS = 180
# 空の応答や壊れたツール呼び出しは、同じ依頼をやり直すと通ることが多い。
RESPONSE_RETRY_DELAYS = (2, 5)
RETRYABLE_FINISH = {"MALFORMED_FUNCTION_CALL", "UNEXPECTED_TOOL_CALL"}


class IncompleteResponse(RuntimeError):
    pass


TOOL_LABELS = {
    "write_file": "ファイルを書き込み中",
    "edit_file": "ファイルを部分修正中",
    "read_file": "ファイルを確認中",
    "search_files": "ファイル内を検索中",
    "list_files": "ファイル一覧を確認中",
    "read_skill": "手順書を確認中",
    "check_files": "ファイル構成と構文を検査中",
    "run_checks": "型・ビルド・試験を確認中",
    "app_forge_install_dependencies": "依存パッケージをインストール中",
}


async def receive(client, model, contents, config, progress, step, totals):
    # 途中で切れた応答のツールを実行しない。署名を含む各パートは順番どおり保持する。
    parts = []
    finish = None
    blocked = None
    usage = {}
    received = progress.data["response_bytes"]
    loop = asyncio.get_running_loop()
    next_update = 0
    progress.record("status", f"Geminiの応答を待っています（{step}回目）。数分かかることがあります。",
                    key="gemini-stream", state="running")
    limit = FIRST_RESPONSE_SECONDS
    try:
        async with asyncio.timeout(limit) as idle:
            stream = await client.models.generate_content_stream(model=model, contents=contents, config=config)
            async for chunk in stream:
                now = loop.time()
                limit = IDLE_SECONDS
                idle.reschedule(now + limit)
                usage.update(usage_of(chunk.usage_metadata))
                received += len(chunk.model_dump_json(exclude_none=True, exclude={"sdk_http_response"}).encode())
                if chunk.prompt_feedback and chunk.prompt_feedback.block_reason:
                    blocked = chunk.prompt_feedback.block_reason
                if chunk.candidates:
                    candidate = chunk.candidates[0]
                    finish = candidate.finish_reason or finish
                    if candidate.content:
                        parts.extend(candidate.content.parts or [])
                if now >= next_update:
                    progress.record("status", f"Geminiの応答を受信中（{step}回目）", key="gemini-stream",
                                    state="running", response=True, response_bytes=received)
                    next_update = now + 2
    except TimeoutError as exc:
        raise TimeoutError(f"Geminiから{limit}秒間応答がありません") from exc
    finally:
        # ストリームの使用量は累積値。再試行があっても各リクエストで一度だけ加算する。
        usage_meter.charge(usage)
        for key, value in usage.items():
            totals[key] = totals.get(key, 0) + value
    if received > progress.data["response_bytes"]:
        progress.record("status", f"Geminiの応答を受信中（{step}回目）", key="gemini-stream",
                        state="running", response=True, response_bytes=received)
    if blocked is None and finish and finish.value in gemini_agent.SOURCE_ANALYSIS_BLOCKED:
        blocked = finish
    if blocked:
        progress.record("error", f"Geminiの安全フィルターにより応答が止められました（{blocked.value}）。")
        raise gemini_agent.ResponseBlocked(f"Gemini response blocked ({blocked.value})")
    if finish is None:
        raise ConnectionError("Geminiの応答が完了前に途切れました。")
    if finish.value in RETRYABLE_FINISH or (finish == types.FinishReason.STOP and not parts):
        raise IncompleteResponse(f"Geminiから有効な応答が返りませんでした（{finish.value}）")
    if finish != types.FinishReason.STOP:
        raise RuntimeError(f"Geminiの応答を完了できませんでした（{finish.value}）。")
    return types.Content(role="model", parts=parts)


async def generate(client, model, contents, config, progress, step, totals):
    # 失敗の種類ごとに回数を数える。混雑の後に通信が切れても、通信の再試行を残す。
    waits = {"quota": gemini_agent.RETRY_DELAYS, "server": gemini_agent.SERVER_RETRY_DELAYS,
             "transport": gemini_agent.SERVER_RETRY_DELAYS[:1], "response": RESPONSE_RETRY_DELAYS}
    used = dict.fromkeys(waits, 0)
    while True:
        try:
            return await receive(client, model, contents, config, progress, step, totals)
        except IncompleteResponse as exc:
            kind, reason, failure = "response", str(exc), exc
        except (TimeoutError, ConnectionError, httpx.TransportError) as exc:
            kind = "transport"
            reason = (str(exc) if isinstance(exc, TimeoutError)
                      else "Geminiとの通信が途切れました")
            failure = (TimeoutError(reason) if isinstance(exc, (TimeoutError, httpx.TimeoutException))
                       else gemini_agent.ProviderUnavailable(reason))
            failure.__cause__ = exc
        except Exception as exc:
            if gemini_agent.quota_error(exc):
                kind, reason = "quota", "Gemini APIの割り当て上限に達しました"
                failure = gemini_agent.QuotaExceeded("Gemini API quota exhausted")
            elif gemini_agent.server_error(exc):
                kind, reason = "server", "Geminiが混雑しています"
                failure = gemini_agent.ProviderUnavailable("Gemini API temporarily unavailable")
            else:
                raise
            failure.__cause__ = exc
        if used[kind] == len(waits[kind]):
            progress.record("error", reason + "。再試行を終了します。")
            raise failure
        delay = waits[kind][used[kind]]
        used[kind] += 1
        progress.record("status", f"{reason}。{delay}秒後に再試行します。",
                        key="gemini-stream", state="running")
        await asyncio.sleep(delay)


RUN_CHECKS_NOTE = (
    " After check_files is ok, install the dependencies and call run_checks, which runs the type check, the "
    "frontend build and the tests for you. Fix the application source for every failure, never the checks, and "
    "do not delete tests. Call it again only after fixing all reported problems: the number of runs is limited. "
    "If it returns unavailable, stop calling it and finish. The final result is decided by the platform checks "
    "that run afterwards, so do not report the application as verified.")


async def gemini_turn(workspace: Path, model: str, specification, instruction, progress,
                      thinking_level="", notes="", text=None, installer=None, *, job_id=None, checker=None) -> dict:
    workspace = workspace.resolve(strict=True)
    prompt = text if text is not None else (
        (instruction_prompt(instruction, specification) if instruction else generation_prompt(specification)) + notes)
    parts = [types.Part.from_text(text=prompt)]
    for path in attachments.documents(workspace, job_id):
        parts.append(types.Part.from_bytes(data=path.read_bytes(), mime_type=attachments.media_type(path)))
    contents = [types.Content(role="user", parts=parts)]
    skills = skill_tool_section()
    tools = {tool.__name__: tool for tool in gemini_agent.sdk_tools(
        workspace, progress, installer, skills=bool(skills), editing=True, checker=checker)}
    config = types.GenerateContentConfig(
        system_instruction=conventions(with_skills=False) + skills + (
            "\nUse the provided tools to create and edit files using project-relative paths. "
            "Work in small batches of files. Do not repeat tool calls whose results you already have. "
            "Use search_files to find every place a change affects. For a small change to an existing file use "
            "edit_file instead of rewriting the whole file with write_file. "
            "You cannot run commands. Call check_files before finishing and fix every problem."
            + (RUN_CHECKS_NOTE if checker else "")) + PLATFORM_CHECKS_NOTE,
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
