"""OpenAI互換APIでの生成。通信だけを偽物にして、送る内容を確かめる。"""
import asyncio
import base64
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import openai
import pytest

from backend.domain import attachments
from backend.domain.generation_progress import Progress
from backend.worker import openai_compatible_agent
from backend.worker.gemini_agent import (RETRY_DELAYS, SERVER_RETRY_DELAYS, ProviderUnavailable, QuotaExceeded,
                                         ResponseBlocked)

REAL = openai.AsyncOpenAI


def message(**fields):
    return {"id": "x", "object": "chat.completion", "created": 0, "model": "test", "choices": [
        {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": None, **fields}}]}


def run(workspace, monkeypatch, replies, job_id=None, checker=None):
    requests, replies = [], iter(replies)

    def send(request):
        requests.append(json.loads(request.content))
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        status, body = reply
        return httpx.Response(status, json=body)

    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **options: REAL(
        **options, http_client=httpx.AsyncClient(transport=httpx.MockTransport(send))))
    asyncio.run(openai_compatible_agent.run(
        workspace, None, None, Progress(workspace, "j"), model="test", base_url="http://llm.test/v1",
        api_key="test-only", prompt_override="作って", job_id=job_id, checker=checker))
    return requests


@pytest.fixture
def waits(monkeypatch):
    """待ち時間を記録だけして、実際には待たない。"""
    waited = []

    async def sleep(seconds):
        waited.append(seconds)
    monkeypatch.setattr(openai_compatible_agent, "asyncio", SimpleNamespace(sleep=sleep, timeout=asyncio.timeout))
    return waited


@pytest.fixture
def job(tmp_path):
    job = uuid4()
    folder = attachments.folder(tmp_path, job)
    folder.mkdir(parents=True)
    (folder / "a.png").write_bytes(b"png-bytes")
    (folder / "b.pdf").write_bytes(b"pdf-bytes")
    return job


DONE = (200, message(content="できました"))


def test_attachments_are_sent_as_valid_data_urls(tmp_path, monkeypatch, job):
    (request,) = run(tmp_path, monkeypatch, [DONE], job)
    text, picture, pdf = request["messages"][1]["content"]
    assert text["text"] == "作って"
    head, data = picture["image_url"]["url"].split(",")
    assert head == "data:image/png;base64" and base64.b64decode(data) == b"png-bytes"
    head, data = pdf["file"]["file_data"].split(",")
    assert head == "data:application/pdf;base64" and base64.b64decode(data) == b"pdf-bytes"


def test_a_server_without_pdf_support_still_gets_the_picture(tmp_path, monkeypatch, job):
    first, second = run(tmp_path, monkeypatch, [(400, {"error": {"message": "unsupported"}}), DONE], job)
    assert [part["type"] for part in first["messages"][1]["content"]] == ["text", "image_url", "file"]
    content = second["messages"][1]["content"]
    assert [part["type"] for part in content] == ["text", "image_url", "text"]
    assert "PDFはこのモデルでは読めません" in content[-1]["text"]


def test_a_long_file_reaches_the_model_whole(tmp_path, monkeypatch):
    source = "\n".join(f"const v{i} = {i}" for i in range(3000))
    (tmp_path / "frontend/src").mkdir(parents=True)
    (tmp_path / "frontend/src/big.ts").write_text(source)
    call = {"id": "c", "type": "function", "function": {
        "name": "read_file", "arguments": json.dumps({"path": "frontend/src/big.ts"})}}
    requests = run(tmp_path, monkeypatch, [(200, message(tool_calls=[call])), DONE])
    assert json.loads(requests[1]["messages"][-1]["content"])["text"] == source


def called(name, **args):
    return (200, message(tool_calls=[{"id": "c", "type": "function", "function": {
        "name": name, "arguments": json.dumps(args)}}]))


def test_it_edits_searches_and_checks_its_own_code(tmp_path, monkeypatch):
    async def checker():
        return {"status": "passed", "problems": []}
    requests = run(tmp_path, monkeypatch, [
        called("write_file", path="backend/main.py", text="a = 1\nb = 2\n"), called("search_files", text="B ="),
        called("edit_file", path="backend/main.py", old_text="b = 2", new_text="b = 3"),
        called("read_skill", path="vue-vuetify-frontend"), called("run_checks"),
        called("shell", command="ls"), called("write_file", path="../escape.py", text="x"), DONE], checker=checker)
    results = [json.loads(request["messages"][-1]["content"]) for request in requests[1:]]
    assert results[1]["matches"] == [{"path": "backend/main.py", "line": 2, "text": "b = 2"}]
    assert results[2]["status"] == "edited" and results[3]["status"] == "read"
    assert results[4] == {"status": "passed", "problems": []}
    assert results[5]["status"] == results[6]["status"] == "rejected"
    assert (tmp_path / "backend/main.py").read_text() == "a = 1\nb = 3\n"
    system = requests[0]["messages"][0]["content"]
    assert "call run_checks" in system and "read_skill で読める手順書" in system
    # 渡していない道具は、一覧にも説明にも載せない。
    (plain,) = run(tmp_path, monkeypatch, [DONE])
    names = {tool["function"]["name"] for tool in plain["tools"]}
    assert "edit_file" in names and not names & {"run_checks", "app_forge_install_dependencies"}
    assert "call run_checks" not in plain["messages"][0]["content"]


def test_arguments_cut_off_midway_are_returned_to_the_model(tmp_path, monkeypatch):
    cut = (200, message(tool_calls=[{"id": "c", "type": "function", "function": {
        "name": "write_file", "arguments": '{"path": "backend/main.py", "text": "a'}}]))
    requests = run(tmp_path, monkeypatch, [cut, DONE])
    assert "JSON" in json.loads(requests[1]["messages"][-1]["content"])["reason"]
    assert not (tmp_path / "backend/main.py").exists()


BUSY = {"error": {"message": "busy"}}


@pytest.mark.parametrize("failures", [
    [(429, BUSY), (503, BUSY), (500, BUSY)], [httpx.ConnectError("x")], [httpx.ReadTimeout("x")],
    [(200, {**message(), "choices": None})]])
def test_a_temporary_failure_is_retried(tmp_path, monkeypatch, waits, failures):
    requests = run(tmp_path, monkeypatch, [*failures, DONE])
    assert len(requests) == len(failures) + 1 and len(waits) == len(failures)
    assert all(request == requests[0] for request in requests)


@pytest.mark.parametrize("failure, error, count", [
    ((429, BUSY), QuotaExceeded, len(RETRY_DELAYS)), ((503, BUSY), ProviderUnavailable, len(SERVER_RETRY_DELAYS)),
    (httpx.ConnectError("x"), ProviderUnavailable, 1), (httpx.ReadTimeout("x"), TimeoutError, 1),
    # 待っても変わらないものは、すぐに止める。
    ((429, {"error": {"message": "x", "code": "insufficient_quota"}}), QuotaExceeded, 0),
    ((401, BUSY), openai.AuthenticationError, 0)])
def test_retries_end_with_a_failure_koyorina_can_explain(tmp_path, monkeypatch, waits, failure, error, count):
    with pytest.raises(error):
        run(tmp_path, monkeypatch, [failure] * 9)
    assert len(waits) == count


@pytest.mark.parametrize("reason, error", [("length", RuntimeError), ("content_filter", ResponseBlocked)])
def test_an_unfinished_answer_is_not_taken_as_done(tmp_path, monkeypatch, reason, error):
    reply = message(content="途中")
    reply["choices"][0]["finish_reason"] = reason
    with pytest.raises(error):
        run(tmp_path, monkeypatch, [(200, reply)])
