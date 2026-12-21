"""テナントの生成ワーカーで、仕様作成用の構造化された回答を取得する。"""
import json
from tempfile import TemporaryDirectory

from backend.core.codex_bridge import CodexTransportClosed, CodexTurnFailed, redacted, usage_limited
from backend.worker.usage_meter import token_counts
from backend.domain.source_specification import SourceAnalysisFormatError
from backend.domain.spec_review import ReviewResult, parse_review
from backend.domain.generation import generation_skills_root
from backend.domain.interview import failure_status, gemini_response_schema, interview_json

# 混雑や通信断は、少し待てば通ることが多い。生成の途中なので長くは待たない。
RETRY_DELAYS = (5, 20)
TRANSIENT_STATUS = {429, 500, 502, 503, 504, 529}
TRANSIENT_ERRORS = {"ConnectionError", "APIConnectionError", "NetworkError", "RemoteProtocolError",
                    "ConnectTimeout", "ReadTimeout", "ClientConnectionError"}
CODEX_TRANSIENT = ("serverOverloaded", "httpConnectionFailed", "responseStreamConnectionFailed",
                   "responseStreamDisconnected", "internalServerError")


def transient(exc: BaseException) -> bool:
    """同じ内容をもう一度送れば通る見込みがあるか。時間切れと枠切れは含めない。"""
    if isinstance(exc, CodexTurnFailed):
        detail = str(exc)
        return not usage_limited(detail) and any(name in detail for name in CODEX_TRANSIENT)
    return (isinstance(exc, CodexTransportClosed) or failure_status(exc) in TRANSIENT_STATUS
            or any(kind.__name__ in TRANSIENT_ERRORS for kind in type(exc).__mro__))


async def codex_text(agent, instruction, contents, model="", effort="", usage=None):
    # Generation authenticates once before starting the job. Other calls authenticate here.
    if not (getattr(agent, "active_job", None) and agent.account_cache) and not await agent.account(refresh=True):
        raise ValueError("Codexの認証が必要です。")
    settings = agent.settings
    model = model or settings.codex_model
    async with agent.bridge_factory(settings.codex_binary, settings.root, str(settings.user_id),
                                    allow_generation=True, codex_dir=agent.codex_dir(),
                                    skills_root=generation_skills_root(required=True)) as bridge:
        thread = await bridge.call("thread/start", {"approvalPolicy": "never",
            "developerInstructions": instruction,
            **({"model": model} if model else {})})
        turn = await bridge.call("turn/start", {"threadId": thread["thread"]["id"],
            **({"effort": effort} if effort else {}),
            "input": [{"type": "text", "text": contents}]})
        text = ""
        while True:
            event = await bridge.notifications.get()
            params = event.get("params", {})
            if event["method"] == "transport/closed":
                raise CodexTransportClosed("Codexの接続が終了しました。")
            if event["method"] == "thread/tokenUsage/updated" and usage is not None:
                # Each text request has a fresh thread. Notifications contain cumulative totals.
                counts = params.get("tokenUsage")
                usage.update(token_counts(counts, "total") or token_counts(counts, "last"))
            if event["method"] == "item/completed":
                item = params.get("item", {})
                if item.get("type") == "agentMessage" and item.get("phase") != "commentary":
                    text = item.get("text", "")
            if event["method"] == "turn/completed" and params["turn"]["id"] == turn["turn"]["id"]:
                if params["turn"]["status"] != "completed":
                    raise CodexTurnFailed({"error": redacted(str(params["turn"].get("error") or ""))})
                return text


async def structured_reply(agent, provider, schema, instruction, contents, *, model="", effort="", usage=None):
    settings = agent.settings
    if provider == "gemini":
        from google.genai import types
        from backend.worker.gemini_agent import configured_client
        async with configured_client().aio as client:
            response = await client.models.generate_content(model=model or settings.gemini_model, contents=contents,
                config=types.GenerateContentConfig(system_instruction=instruction, response_mime_type="application/json",
                                                    thinking_config=types.ThinkingConfig(thinking_level=effort.upper()) if effort else None,
                                                    response_schema=gemini_response_schema(schema)))
        if usage is not None:
            from backend.worker.gemini_generation import usage_of
            usage.update(usage_of(getattr(response, "usage_metadata", None)))
        if schema is ReviewResult:
            from backend.worker.gemini_agent import SOURCE_ANALYSIS_BLOCKED, source_analysis_finish_reason
            finish = source_analysis_finish_reason(response)
            if finish in SOURCE_ANALYSIS_BLOCKED:
                raise SourceAnalysisFormatError("blocked_response")
            if finish == "MAX_TOKENS":
                raise SourceAnalysisFormatError("truncated_response")
            parsed = getattr(response, "parsed", None)
            return parse_review(getattr(response, "text", None), parsed)
        return schema.model_validate_json(response.text)

    instruction += "\n次のスキーマに合うJSONだけを返してください。\n" + json.dumps(schema.model_json_schema(), ensure_ascii=False)
    if provider == "codex":
        text = await codex_text(agent, instruction, contents, model, effort, usage)
    elif provider == "openai_compatible":
        from openai import AsyncOpenAI
        async with AsyncOpenAI(api_key=settings.openai_compatible_api_key.get_secret_value(),
                               base_url=settings.openai_compatible_base_url) as client:
            response = await client.chat.completions.create(model=model or settings.openai_compatible_model,
                messages=[{"role": "system", "content": instruction}, {"role": "user", "content": contents}])
            if usage is not None:
                from backend.worker.openai_compatible_agent import usage_of
                usage.update(usage_of(response))
            text = response.choices[0].message.content
    elif provider == "claude":
        from claude_agent_sdk import ClaudeAgentOptions, query
        from backend.worker.claude_agent import endpoint_env
        text = ""
        with TemporaryDirectory() as directory:
            options = ClaudeAgentOptions(system_prompt=instruction, env=endpoint_env(directory), cwd=directory,
                tools=[], setting_sources=[], strict_mcp_config=True, model=model or settings.claude_model, effort=effort or None, max_turns=1)
            async for message in query(prompt=contents, options=options):
                if type(message).__name__ == "ResultMessage" and not message.is_error:
                    if usage is not None:
                        from backend.worker.claude_agent import usage_of
                        usage.update(usage_of(getattr(message, "usage", None)))
                    text = message.result
    else:
        raise ValueError("未対応の生成AIです。")
    if schema is ReviewResult:
        return parse_review(text)
    return schema.model_validate_json(interview_json(text or ""))
