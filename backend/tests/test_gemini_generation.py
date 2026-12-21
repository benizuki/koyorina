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
        return types.HttpResponse(body=json.dumps({
            "candidates": [{"finishReason": "STOP", "content": {"role": "model", "parts": parts}}],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 4, "totalTokenCount": 14}}))

    monkeypatch.setattr(client._api_client, "async_request", request)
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
        "write_file", "read_file", "list_files", "check_files", "app_forge_install_dependencies"}
    parts = first["contents"][0]["parts"]
    assert parts[0]["text"].endswith("修正してください" if vertex else "NOTE")
    assert {part["inlineData"]["mime_type"] for part in parts[1:]} == {"image/png", "application/pdf"}
    assert requests[1]["contents"][1]["parts"][0]["thoughtSignature"] == "YWJj"
    results = requests[1]["contents"][2]["parts"]
    assert [part["functionResponse"]["response"]["status"] for part in results] == [
        "written", "rejected", "installed", "rejected"]
    assert any(e["message"] == "作成しました。" for e in progress.data["events"])


@pytest.mark.parametrize("status, expected, attempts", [
    (429, gemini_agent.QuotaExceeded, 1),
    (503, gemini_agent.ProviderUnavailable, 2),
])
def test_gemini_generation_handles_service_errors(monkeypatch, status, expected, attempts):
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
    with pytest.raises(expected):
        asyncio.run(generate(SimpleNamespace(models=SimpleNamespace(generate_content=fail)), "model", [], None))
    assert count == attempts
