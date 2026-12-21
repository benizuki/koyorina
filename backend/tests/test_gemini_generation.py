"""実際のgoogle-genaiのリクエスト変換を使い、通信部分だけを差し替える。"""
import asyncio
import json
from uuid import uuid4

import pytest
from google import genai
from google.auth.credentials import AnonymousCredentials
from google.genai import types

from backend.domain import attachments
from backend.domain.generation_progress import Progress
from backend.domain.projects import ProjectInput
from backend.tests.test_projects import INPUT
from backend.worker import gemini_agent, usage_meter
from backend.worker.gemini_generation import gemini_turn


@pytest.mark.parametrize("vertex", [False, True])
def test_gemini_generation(tmp_path, monkeypatch, vertex):
    client = (genai.Client(vertexai=True, project="test", location="global", credentials=AnonymousCredentials(),
                           http_options=types.HttpOptions(api_version="v1"))
              if vertex else genai.Client(api_key="test-only"))
    monkeypatch.setattr(gemini_agent, "configured_client", lambda: client)
    requests = []
    installed = []
    job_id = uuid4()
    folder = attachments.folder(tmp_path, job_id)
    folder.mkdir(parents=True)
    (folder / "image.png").write_bytes(b"image")
    (folder / "guide.pdf").write_bytes(b"pdf")

    async def install():
        installed.append(True)
        return {"status": "installed"}

    async def request(method, path, body, *args, **kwargs):
        requests.append(body)
        if len(requests) == 1:
            parts = [{"functionCall": {"name": name, "args": arguments}} for name, arguments in [
                ("write_file", {"path": "backend/main.py", "text": "app = 1"}),
                ("write_file", {"path": "../escape.py", "text": "x"}),
                ("app_forge_install_dependencies", {}),
                ("shell", {"command": "invalid"}),
            ]]
            parts[0]["thoughtSignature"] = "YWJj"
        else:
            parts = [{"text": "作成しました。"}]
        async def chunks():
            yield types.HttpResponse(body=json.dumps({
                "candidates": [{"content": {"role": "model", "parts": parts[:1]}}],
                "usageMetadata": {"promptTokenCount": 10, "totalTokenCount": 10}}))
            assert progress.data["response_bytes"] > 0
            assert progress.data["events"][-1]["state"] == "running"
            yield types.HttpResponse(body=json.dumps({
                "candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": parts[1:]}}],
                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 4, "totalTokenCount": 14}}))
        return chunks()

    monkeypatch.setattr(client._api_client, "async_request_streamed", request)
    progress = Progress(tmp_path, "j")

    async def run():
        spent = usage_meter.start()
        result = await gemini_turn(tmp_path, "gemini-3.8-flash", ProjectInput(**INPUT), None,
                                   progress, thinking_level="high", notes="NOTE", installer=install,
                                   text="修正してください" if vertex else None, job_id=job_id)
        assert result == spent == {"input_tokens": 20, "output_tokens": 8, "total_tokens": 28}

    asyncio.run(run())
    assert len(requests) == 2 and installed == [True]
    assert (tmp_path / "backend/main.py").read_text() == "app = 1"
    assert not (tmp_path.parent / "escape.py").exists()
    first = requests[0]
    assert first["generationConfig"]["thinkingConfig"]["thinking_level"] == "HIGH"
    assert {f["name"] for tool in first["tools"] for f in tool["functionDeclarations"]} == {
        "write_file", "read_file", "list_files", "check_files", "edit_file", "search_files", "read_skill",
        "app_forge_install_dependencies"}
    parts = first["contents"][0]["parts"]
    assert parts[0]["text"].endswith("修正してください" if vertex else "NOTE")
    assert {part["inlineData"]["mime_type"] for part in parts[1:]} == {"image/png", "application/pdf"}
    assert requests[1]["contents"][1]["parts"][0]["thoughtSignature"] == "YWJj"
    results = requests[1]["contents"][2]["parts"]
    assert [part["functionResponse"]["response"]["status"] for part in results] == [
        "written", "rejected", "installed", "rejected"]
    assert any(e["message"] == "作成しました。" for e in progress.data["events"])


@pytest.mark.parametrize("status, expected, attempts", [
    (429, gemini_agent.QuotaExceeded, 3),
    (503, gemini_agent.ProviderUnavailable, 2),
])
def test_gemini_generation_handles_service_errors(tmp_path, monkeypatch, status, expected, attempts):
    from google.genai.errors import ClientError, ServerError
    from types import SimpleNamespace
    from backend.worker.gemini_generation import generate

    count = 0

    async def fail(**kwargs):
        nonlocal count
        count += 1
        error = ServerError if status == 503 else ClientError
        raise error(status, {"error": {"code": status, "message": "unavailable"}})

    monkeypatch.setattr(gemini_agent, "SERVER_RETRY_DELAYS", (0,))
    monkeypatch.setattr(gemini_agent, "RETRY_DELAYS", (0, 0))
    with pytest.raises(expected):
        client = SimpleNamespace(models=SimpleNamespace(generate_content_stream=fail))
        asyncio.run(generate(client, "model", [], None, Progress(tmp_path, "j"), 1, {}))
    assert count == attempts


@pytest.mark.parametrize("case", ["timeout", "disconnect", "repeat", "cancel", "truncated"])
def test_gemini_stream_safety(tmp_path, monkeypatch, case):
    from backend.worker import gemini_generation

    client = genai.Client(api_key="test-only")
    monkeypatch.setattr(gemini_agent, "configured_client", lambda: client)
    monkeypatch.setattr(gemini_agent, "SERVER_RETRY_DELAYS", (0,))
    monkeypatch.setattr(gemini_generation, "IDLE_SECONDS", 0.05)
    progress = Progress(tmp_path, "job")
    requests = 0
    installs = []

    async def install():
        installs.append(True)
        return {"status": "installed"}

    async def request(*args, **kwargs):
        nonlocal requests
        requests += 1

        async def chunks():
            if requests == 2 and case == "disconnect":
                for text in ("api_", "key=confidential"):
                    yield types.HttpResponse(body=json.dumps({"candidates": [
                        {"content": {"parts": [{"text": text}]}}]}))
                yield types.HttpResponse(body='{"candidates":[{"finishReason":"STOP"}]}')
                return
            yield types.HttpResponse(body=json.dumps({"candidates": [{"content": {"parts": [
                {"thought": True, "text": "private thought"},
                {"functionCall": {"name": "app_forge_install_dependencies", "args": {}}},
            ]}}]}))
            assert progress.data["last_response_at"]
            if case == "timeout":
                await asyncio.sleep(1)
            if case == "cancel":
                raise asyncio.CancelledError()
            if case == "repeat":
                yield types.HttpResponse(body='{"candidates":[{"finishReason":"STOP"}]}')
            if case == "truncated":
                yield types.HttpResponse(body='{"candidates":[{"finishReason":"MAX_TOKENS"}]}')
        return chunks()

    monkeypatch.setattr(client._api_client, "async_request_streamed", request)
    task = gemini_turn(tmp_path, "gemini-3.8-flash", None, None, progress, text="test", installer=install)
    if case == "disconnect":
        asyncio.run(task)
        assert requests == 2
    else:
        error = {"timeout": TimeoutError, "cancel": asyncio.CancelledError}.get(case, RuntimeError)
        with pytest.raises(error):
            asyncio.run(task)
        assert requests == {"timeout": 2, "repeat": 3}.get(case, 1)
    assert len(installs) == (2 if case == "repeat" else 0)
    events = Progress.read(tmp_path)["events"]
    assert not any(e["state"] == "running" for e in events)
    assert "private thought" not in str(events)
    assert "confidential" not in str(events)


def scripted_turn(tmp_path, monkeypatch, replies, installer=None, checker=None):
    """決めた応答を順に返すGeminiで1ターン回す。例外を置くと、その回の通信が失敗する。"""
    from backend.worker import gemini_generation

    client = genai.Client(api_key="test-only")
    monkeypatch.setattr(gemini_agent, "configured_client", lambda: client)
    monkeypatch.setattr(gemini_agent, "RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(gemini_agent, "SERVER_RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(gemini_generation, "RESPONSE_RETRY_DELAYS", (0, 0))
    requests = []

    async def request(method, path, body, *args, **kwargs):
        reply = replies[len(requests)]
        requests.append(body)
        if isinstance(reply, Exception):
            raise reply

        async def chunks():
            yield types.HttpResponse(body=json.dumps(reply))
        return chunks()

    monkeypatch.setattr(client._api_client, "async_request_streamed", request)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    turn = gemini_turn(workspace, "gemini-3.8-flash", None, None, Progress(tmp_path, "job"),
                       text="test", installer=installer, checker=checker)
    return workspace, requests, turn


def reply(*parts, finish="STOP"):
    return {"candidates": [{"finishReason": finish, "content": {"role": "model", "parts": list(parts)}}]}


def write(path):
    return {"functionCall": {"name": "write_file", "args": {"path": path, "text": "x = 1"}}}


DONE = reply({"text": "作成しました。"})


@pytest.mark.parametrize("first_limit, attempts", [(5, 1), (0.05, 2)])
def test_first_response_has_its_own_limit(tmp_path, monkeypatch, first_limit, attempts):
    from types import SimpleNamespace
    from backend.worker import gemini_generation

    monkeypatch.setattr(gemini_agent, "SERVER_RETRY_DELAYS", (0,))
    monkeypatch.setattr(gemini_generation, "FIRST_RESPONSE_SECONDS", first_limit)
    monkeypatch.setattr(gemini_generation, "IDLE_SECONDS", 0.05)
    count = 0

    async def stream(**kwargs):
        nonlocal count
        count += 1

        async def chunks():
            await asyncio.sleep(0.2)
            yield types.GenerateContentResponse.model_validate(DONE)
        return chunks()

    client = SimpleNamespace(models=SimpleNamespace(generate_content_stream=stream))
    turn = gemini_generation.generate(client, "model", [], None, Progress(tmp_path, "job"), 1, {})
    if attempts == 1:
        assert asyncio.run(turn).parts[0].text == "作成しました。"
    else:
        with pytest.raises(TimeoutError, match="0.05秒間"):
            asyncio.run(turn)
    assert count == attempts


def test_temporary_failures_do_not_discard_the_turn(tmp_path, monkeypatch):
    import httpx
    from google.genai.errors import ClientError, ServerError
    quota = ClientError(429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "per minute"}})
    busy = ServerError(503, {"error": {"code": 503, "message": "unavailable"}})
    replies = [reply(write("backend/main.py")), quota, busy, httpx.ReadError("closed"), reply(),
               reply(finish="MALFORMED_FUNCTION_CALL"), DONE]
    workspace, requests, turn = scripted_turn(tmp_path, monkeypatch, replies)
    asyncio.run(turn)
    assert len(requests) == len(replies)
    assert (workspace / "backend/main.py").is_file()
    # 失敗した応答は履歴に残さず、同じ依頼をやり直す。
    assert all(body["contents"] == requests[1]["contents"] for body in requests[2:])


@pytest.mark.parametrize("bad", [reply(), reply(finish="MALFORMED_FUNCTION_CALL")])
def test_unusable_responses_stop_after_bounded_retries(tmp_path, monkeypatch, bad):
    _, requests, turn = scripted_turn(tmp_path, monkeypatch, [bad] * 3)
    with pytest.raises(RuntimeError, match="有効な応答"):
        asyncio.run(turn)
    assert len(requests) == 3


@pytest.mark.parametrize("blocked, reason", [
    ({"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}}, "PROHIBITED_CONTENT"),
    (reply({"text": "途中"}, finish="SAFETY"), "SAFETY"),
])
def test_blocked_responses_are_not_retried_as_disconnects(tmp_path, monkeypatch, blocked, reason):
    _, requests, turn = scripted_turn(tmp_path, monkeypatch, [blocked])
    with pytest.raises(gemini_agent.ResponseBlocked, match=reason):
        asyncio.run(turn)
    assert len(requests) == 1
    assert any("安全フィルター" in event["message"] for event in Progress.read(tmp_path)["events"])


def test_tool_failures_are_returned_to_the_model(tmp_path, monkeypatch):
    async def install():
        raise RuntimeError("/private/path")

    calls = reply(write("frontend/src/App.ts"), write("frontend/src/App.ts/util.ts"),
                  {"functionCall": {"name": "app_forge_install_dependencies", "args": {}}})
    _, requests, turn = scripted_turn(tmp_path, monkeypatch, [calls, DONE], install)
    asyncio.run(turn)
    results = [part["functionResponse"]["response"] for part in requests[1]["contents"][2]["parts"]]
    assert [result["status"] for result in results] == ["written", "rejected", "rejected"]
    assert "/private/path" not in str(results)


def test_storage_failures_still_stop_the_turn(tmp_path, monkeypatch):
    import errno

    async def install():
        raise OSError(errno.ENOSPC, "No space left on device")

    calls = reply({"functionCall": {"name": "app_forge_install_dependencies", "args": {}}})
    _, requests, turn = scripted_turn(tmp_path, monkeypatch, [calls, DONE], install)
    with pytest.raises(OSError):
        asyncio.run(turn)
    assert len(requests) == 1


def test_gemini_can_read_the_skills_it_is_told_about(tmp_path, monkeypatch):
    call = reply({"functionCall": {"name": "read_skill", "args": {"path": "vue-vuetify-frontend/SKILL.md"}}})
    workspace, requests, turn = scripted_turn(tmp_path, monkeypatch, [call, DONE])
    asyncio.run(turn)
    system = json.dumps(requests[0]["systemInstruction"], ensure_ascii=False)
    assert "read_skill で読める手順書" in system and "vue-vuetify-frontend" in system
    # 作業場所の置き場は読めないので、そちらの案内は載せない。
    assert "この作業場所にあるスキル" not in system
    result = requests[1]["contents"][2]["parts"][0]["functionResponse"]["response"]
    assert result["status"] == "read" and "vue-vuetify-frontend/assets/package.json" in result["files"]
    assert not list(workspace.iterdir())
    assert any("手順書を確認しました" in event["message"] for event in Progress.read(tmp_path)["events"])


def test_gemini_is_not_offered_skills_when_none_are_installed(tmp_path, monkeypatch):
    from backend.domain import generation

    monkeypatch.delenv("GENERATION_SKILLS_ROOT", raising=False)
    monkeypatch.setattr(generation, "PACKAGED_GENERATION_SKILLS", tmp_path / "missing")
    _, requests, turn = scripted_turn(tmp_path, monkeypatch, [DONE])
    asyncio.run(turn)
    assert "read_skill" not in json.dumps(requests[0])


def test_models_without_commands_know_the_platform_runs_the_checks(tmp_path, monkeypatch):
    """検査は基盤が行う。「実行していません」と報告されると、検査されていないように読める。"""
    import openai
    from backend.domain.generation import PLATFORM_CHECKS_NOTE, conventions
    from backend.worker import openai_compatible_agent

    _, requests, turn = scripted_turn(tmp_path, monkeypatch, [DONE])
    asyncio.run(turn)
    assert PLATFORM_CHECKS_NOTE in requests[0]["systemInstruction"]["parts"][0]["text"]

    class Sent(Exception):
        pass

    def send(request):
        raise Sent(json.loads(request.content)["messages"][0]["content"])

    import httpx
    real = openai.AsyncOpenAI
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **options: real(
        **options, http_client=httpx.AsyncClient(transport=httpx.MockTransport(send))))
    seen = []
    try:
        asyncio.run(openai_compatible_agent.run(
            tmp_path, None, None, Progress(tmp_path, "openai"), model="test", base_url="http://llm.test/v1",
            api_key="test-only", prompt_override="test"))
    except Exception as exc:
        while exc is not None:
            seen += [str(exc)] if isinstance(exc, Sent) else []
            exc = exc.__cause__ or exc.__context__
    assert seen and PLATFORM_CHECKS_NOTE in seen[0]
    # Codexは自分で検査を実行できるので、共通の規約には入れない。
    assert PLATFORM_CHECKS_NOTE not in conventions()


def test_gemini_edits_searches_and_checks_its_own_code(tmp_path, monkeypatch):
    def call(name, **args):
        return reply({"functionCall": {"name": name, "args": args}})

    async def checker():
        return {"status": "passed", "problems": []}

    workspace, requests, turn = scripted_turn(tmp_path, monkeypatch, [
        call("write_file", path="backend/main.py", text="a = 1\nb = 2\n"), call("search_files", text="B ="),
        call("edit_file", path="backend/main.py", old_text="b = 2", new_text="b = 3"),
        call("run_checks"), DONE], checker=checker)
    asyncio.run(turn)
    results = [request["contents"][-1]["parts"][0]["functionResponse"]["response"] for request in requests[1:]]
    assert results[1]["matches"] == [{"path": "backend/main.py", "line": 2, "text": "b = 2"}]
    assert results[2]["status"] == "edited" and results[2]["line"] == 2
    assert results[3] == {"status": "passed", "problems": []}
    assert (workspace / "backend/main.py").read_text() == "a = 1\nb = 3\n"
    assert "call run_checks" in json.dumps(requests[0]["systemInstruction"])


def test_run_checks_is_not_mentioned_when_it_is_not_available(tmp_path, monkeypatch):
    _, requests, turn = scripted_turn(tmp_path, monkeypatch, [DONE])
    asyncio.run(turn)
    assert "call run_checks" not in json.dumps(requests[0]["systemInstruction"])
    assert all(f["name"] != "run_checks" for tool in requests[0]["tools"] for f in tool["functionDeclarations"])
