"""OpenAI SDK compatible generation provider.

The endpoint is configured by App Forge and is never supplied by a user.  The
model receives only the same workspace tools as the Gemini provider.
"""
import asyncio
import base64
import inspect
import json
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

from backend.domain import attachments
from backend.domain.generation import conventions, generation_prompt, instruction_prompt
from backend.domain.generation_progress import safe_report
from backend.worker import usage_meter
from backend.worker.gemini_agent import (RETRY_DELAYS, SERVER_RETRY_DELAYS, ProviderUnavailable, QuotaExceeded,
                                         ResponseBlocked, generation_tools, tool_instructions)
from backend.worker.gemini_generation import invoke

TURN_TIMEOUT = 1800
MAX_TOOL_ROUNDS = 128
# 応答は一括で届く。手元で動かすモデルは1回に数分かかるので、Geminiの最初の応答と同じだけ待つ。
RESPONSE_SECONDS = 600.0
CONNECT_SECONDS = 10.0
RETRY_KEY = "openai-compatible-retry"


def usage_of(response) -> dict:
    usage = getattr(response, "usage", None)
    if usage is None:
        return {}
    result = {}
    for target, source in (("input_tokens", "prompt_tokens"),
                           ("output_tokens", "completion_tokens"),
                           ("total_tokens", "total_tokens")):
        value = getattr(usage, source, None)
        if isinstance(value, int) and value >= 0:
            result[target] = value
    return result


def tool_specs(tools: list) -> list[dict]:
    """共通の道具を、OpenAI互換APIの関数の宣言にする。引数はすべて必須の文字列。"""
    specs = []
    for tool in tools:
        names = list(inspect.signature(tool).parameters)
        specs.append({"type": "function", "function": {
            "name": tool.__name__, "description": (tool.__doc__ or tool.__name__).strip(),
            "parameters": {"type": "object", "properties": {name: {"type": "string"} for name in names},
                           "required": names, "additionalProperties": False}}})
    return specs


async def complete(client, request: dict, progress):
    """1回の応答を受け取る。混雑と通信断は待ってやり直し、依頼の誤り（400など）はそのまま返す。"""
    from openai import APIConnectionError, APIStatusError, APITimeoutError
    # 失敗の種類ごとに回数を数える。混雑の後に通信が切れても、通信の再試行を残す。
    waits = {"quota": RETRY_DELAYS, "server": SERVER_RETRY_DELAYS, "transport": SERVER_RETRY_DELAYS[:1]}
    used = dict.fromkeys(waits, 0)
    while True:
        try:
            response = await client.chat.completions.create(**request)
            if response.choices:
                if any(used.values()):
                    progress.record("status", "接続先との通信が戻りました。", key=RETRY_KEY, state="done")
                return response
            # 中継サービスは、提供元の障害を200のまま choices なしで返すことがある。
            kind, reason = "server", "接続先から有効な応答が返りませんでした"
            failure = ProviderUnavailable("OpenAI-compatible API returned no choices")
        except APITimeoutError as exc:
            kind, reason, failure = "transport", "接続先から時間内に応答がありません", TimeoutError(str(exc))
        except APIConnectionError as exc:
            kind, reason = "transport", "接続先との通信が途切れました"
            failure = ProviderUnavailable(f"OpenAI-compatible API connection failed: {exc}")
        except APIStatusError as exc:
            if exc.status_code == 429:
                kind, reason = "quota", "接続先の利用上限に達しました"
                failure = QuotaExceeded("OpenAI-compatible API rate limited")
                if exc.code == "insufficient_quota":  # 残高不足。待っても戻らない。
                    raise failure from exc
            elif exc.status_code == 408 or exc.status_code >= 500:
                kind, reason = "server", "接続先が混雑しています"
                failure = ProviderUnavailable(f"OpenAI-compatible API unavailable ({exc.status_code})")
            else:
                raise
        if used[kind] == len(waits[kind]):
            progress.record("error", reason + "。再試行を終了します。")
            raise failure
        delay = waits[kind][used[kind]]
        used[kind] += 1
        progress.record("status", f"{reason}。{delay}秒後に再試行します。", key=RETRY_KEY, state="running")
        await asyncio.sleep(delay)


def _data_url(path: Path) -> str:
    return f"data:{attachments.media_type(path)};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"


def _content(response) -> str:
    return (getattr(response, "content", None) or "").strip()


async def run(workspace: Path, specification, instruction, progress, *, model: str,
              base_url: str, api_key: str, installer=None, notes="", prompt_override=None, job_id=None, checker=None) -> dict:
    if not base_url or not api_key or not model:
        raise ProviderUnavailable("OpenAI互換APIの接続設定が不足しています。")
    try:
        from openai import APIStatusError, AsyncOpenAI, Timeout
    except ImportError as exc:
        raise ProviderUnavailable("OpenAI SDKが生成Podにインストールされていません。") from exc

    headers = {}
    if urlparse(base_url).hostname == "openrouter.ai":
        # OpenRouterのランキング用メタデータ。認証情報やプロンプトは入れない。
        headers = {"HTTP-Referer": os.getenv("OPENAI_COMPATIBLE_REFERER", "http://app-forge.local"),
                   "X-OpenRouter-Title": os.getenv("OPENAI_COMPATIBLE_TITLE", "App Forge")}
    client = AsyncOpenAI(api_key=api_key, base_url=base_url.rstrip("/"),
                         default_headers=headers or None, timeout=Timeout(RESPONSE_SECONDS, connect=CONNECT_SECONDS), max_retries=0)
    tools = {tool.__name__: tool for tool in generation_tools(workspace, progress, installer, checker)}
    specs = tool_specs(list(tools.values()))
    text = (prompt_override if prompt_override is not None else
            (instruction_prompt(instruction, specification) if instruction else generation_prompt(specification))) + notes
    messages = [{"role": "system", "content": conventions(with_skills=False) + tool_instructions(tools)},
                {"role": "user", "content": text}]
    pictures = attachments.images(workspace, job_id)
    pdfs = [path for path in attachments.documents(workspace, job_id) if path not in pictures]
    if pictures or pdfs:
        # OpenAI互換APIで共通の画像入力形式。非対応モデルは提供元側で明示的に
        # 400を返すため、生成経路のログに原因を残し、勝手な別APIへ切り替えない。
        content = [{"type": "text", "text": text}]
        for path in pictures:
            content.append({"type": "image_url", "image_url": {"url": _data_url(path)}})
        for path in pdfs:
            content.append({"type": "file", "file": {"filename": path.name, "file_data": _data_url(path)}})
        messages[1]["content"] = content
    usage = {}
    progress.record("status", f"生成を開始しました（{model}／OpenAI互換API）。応答を待っています。")
    try:
        async with asyncio.timeout(TURN_TIMEOUT):
            for _ in range(MAX_TOOL_ROUNDS):
                request = {"model": model, "messages": messages, "tools": specs, "tool_choice": "auto"}
                try:
                    response = await complete(client, request, progress)
                except APIStatusError as exc:
                    # PDFの入力に対応しない接続先は多い。PDFだけを外して続け、読めていないことを伝える。
                    if not pdfs or len(messages) != 2 or exc.status_code not in {400, 415, 422}:
                        raise
                    pdfs = []
                    messages[1]["content"] = [part for part in content if part["type"] != "file"] + [
                        {"type": "text", "text": "添付のPDFはこのモデルでは読めません。内容を推測せず、"
                                                 "読めなかったことを最後の報告に書いてください。"}]
                    progress.record("status", "接続先がPDFの入力を受け付けないため、PDFを除いて続けます。")
                    response = await complete(client, request, progress)
                current = usage_of(response)
                # 途中で失敗しても、届いた応答のぶんは記録に残す。
                usage_meter.charge(current)
                for key, value in current.items():
                    usage[key] = usage.get(key, 0) + value
                choice = response.choices[0]
                message = choice.message
                if message.content:
                    progress.record("codex", safe_report(message.content), response=True,
                                    key="openai-compatible-response")
                calls = message.tool_calls or []
                serialized = (message.model_dump(exclude_none=True)
                              if hasattr(message, "model_dump") else
                              {"role": "assistant", "content": message.content,
                               "tool_calls": [{"id": call.id, "type": "function",
                                                "function": {"name": call.function.name,
                                                              "arguments": call.function.arguments}}
                                               for call in calls]})
                messages.append(serialized)
                if choice.finish_reason == "content_filter":
                    raise ResponseBlocked("OpenAI-compatible response blocked (content_filter)")
                if not calls:
                    if choice.finish_reason == "length":
                        # 途中で切れた報告を、完成として扱わない。
                        raise RuntimeError("OpenAI互換APIの応答が長さの上限で途切れました。")
                    return usage
                for call in calls:
                    try:
                        args = json.loads(call.function.arguments or "{}")
                    except ValueError:
                        args = None
                    result = (await invoke(SimpleNamespace(name=call.function.name, args=args), tools)
                              if isinstance(args, dict) else
                              {"status": "rejected", "reason": "引数がJSONとして読めません。長い場合は小さく分けてください。"})
                    messages.append({"role": "tool", "tool_call_id": call.id,
                                    # 途中で切らない。切れたまま渡すと、続きが無いものとして上書きされる。
                                    # 大きさは道具の側（1ファイルの上限・一覧の件数）で抑えている。
                                    "content": json.dumps(result, ensure_ascii=False)})
                progress.record("activity", "OpenAI互換APIのツール処理を続けています。",
                                key="openai-compatible-tools", state="running")
        raise ProviderUnavailable("OpenAI互換APIのツール処理が上限に達しました。")
    finally:
        await client.close()
