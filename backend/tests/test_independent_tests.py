import asyncio
import io
import json
import runpy
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.domain import acceptance
from backend.domain.multi_model import Findings, Plan
from backend.domain.toolchain import argv_for
from backend.tests.test_codex_generation import BUNDLE, INPUT, settings
from backend.tests.test_multi_model import PLAN, REVIEWER
from backend.worker.agent import Agent, GenerationFromSourceInput
from backend.worker.specification_ai import structured_reply

API = dict(operation="GET", target="/api/items", status=200, body="", contains="備品")
TEXT = dict(operation="text", target="備品", status=0, body="", contains="")
SUITE = {"cases": [{"title": "REQ-001 備品を検索できる", "steps": [API]},
                   {"title": "一覧を表示できる", "steps": [TEXT]}]}


@pytest.mark.parametrize("steps", [
    [], [API, TEXT], [{**TEXT, "operation": "click"}], [{**API, "target": "https://example.com"}],
    [{**API, "target": "/api/../admin"}], [{**API, "target": "/api/items\r\nother"}],
    [{**API, "operation": "POST", "body": '{"password":"value"}'}], [{**API, "status": 500}],
    [{**API, "body": "command"}], [TEXT] * 5,
])
def test_invalid_test_steps_are_rejected(steps):
    with pytest.raises(ValidationError):
        acceptance.Scenario(title="試験", steps=steps)


def test_gemini_suite_schema(monkeypatch):
    class Client:
        async def __aenter__(self):
            return SimpleNamespace(models=self)

        async def __aexit__(self, *_):
            pass

        async def generate_content(self, *, model, config, contents):
            assert not config.tools and config.response_mime_type == "application/json"
            return SimpleNamespace(text=json.dumps(SUITE))

    monkeypatch.setattr("backend.worker.gemini_agent.configured_client", lambda: SimpleNamespace(aio=Client()))
    suite = asyncio.run(structured_reply(SimpleNamespace(settings=None), "gemini", acceptance.Suite,
                                        acceptance.INSTRUCTION, "spec", model=REVIEWER["model"]))
    assert suite.model_dump() == SUITE


def test_api_probe_uses_only_local_server_and_reports_step(monkeypatch):
    probe = runpy.run_path(str(Path(__file__).parents[2] / "docker/agent/app_probe.py"))
    requests = []

    class Connection:
        def __init__(self, host, port, timeout):
            assert host == "127.0.0.1" and port == probe["PORT"]

        def request(self, method, path, body, headers):
            assert headers["X-Forge-Auth"] == "test-only"
            requests.append((method, path, body))

        def getresponse(self):
            return SimpleNamespace(status=200, read=lambda _: "備品".encode())

        def close(self):
            pass

    run = probe["api_scenario"]
    monkeypatch.setitem(run.__globals__, "HTTPConnection", Connection)
    post = {**API, "operation": "POST", "body": '{"name":"備品"}'}
    assert run([post, API], "test-only") == 20
    assert requests == [("POST", "/api/items", post["body"].encode()), ("GET", "/api/items", None)]
    assert run([API, {**API, "contains": "なし"}], "test-only") == 22
    assert run([{**API, "status": 422}], "test-only") == 21


@pytest.mark.parametrize("mode", ["repair", "timeout", "cancel", "unavailable", "blocked", "persistent"])
def test_tester_overlaps_coding_and_uses_final_attempt(tmp_path, monkeypatch, mode):
    agent = Agent(settings(tmp_path))
    payload = GenerationFromSourceInput(job_id=uuid4(), project_id=uuid4(), specification=INPUT,
        generator="gemini", model="gemini-2.5-flash", source_bundle=BUNDLE, instruction="検索を追加\napi_key=hidden",
        planner=REVIEWER, tester=REVIEWER, reviewer=REVIEWER)
    agent.project_path(payload.project_id).mkdir(parents=True)
    testing, coding, stopped = asyncio.Event(), asyncio.Event(), asyncio.Event()
    requests, runs, repairs, checks = [], [], [], []

    async def reply(agent, provider, schema, instruction, contents, *, model, usage):
        if schema is Plan:
            return Plan(**PLAN)
        if schema is Findings:
            return Findings(issues=[])
        requests.append(json.loads(contents))
        testing.set()
        try:
            await coding.wait()
            if mode == "cancel":
                await asyncio.Future()
            usage["total_tokens"] = 33
            if mode == "timeout":
                raise TimeoutError("private")
            return schema(**SUITE)
        finally:
            stopped.set()

    async def code(workspace, *args, text=None, **kwargs):
        if text:
            repairs.append(text)
            return {}
        await testing.wait()
        coding.set()
        if mode == "cancel":
            await asyncio.Future()
        (workspace / ".venv/bin").mkdir(parents=True)
        (workspace / ".venv/bin/python").touch()
        return {}

    async def ready(*args, **kwargs):
        return []

    async def sandbox(*args, **kwargs):
        return "unavailable" if mode == "blocked" else ""

    async def runtime(workspace, states, progress):
        checks.append(1)
        states["api"] = "passed"
        return []

    async def probe(workspace, step, environment, timeout, *, input_bytes):
        args = argv_for(workspace, step)
        assert "--unshare-net" in args and "--unshare-pid" in args
        assert args[args.index(str(workspace.resolve())) - 1] == "--ro-bind"
        assert set(environment) == {"PATH"}
        runs.append(json.loads(input_bytes))
        if mode == "unavailable":
            return 0, ""  # Old probe version, no scenario ran.
        if mode == "persistent" and step.argv[-1] == "test-api":
            return 21, ""
        return (21 if len(runs) == 1 else 20), ""

    monkeypatch.setattr(agent, "acquire_storage_lock", lambda _: io.BytesIO())
    monkeypatch.setattr(agent, "prepare_dependencies", ready)
    monkeypatch.setattr("backend.worker.agent.code_history.record", ready)
    monkeypatch.setattr("backend.worker.agent.structured_reply", reply)
    monkeypatch.setattr("backend.worker.agent.gemini_turn", code)
    monkeypatch.setattr("backend.worker.toolchain_runner.sandbox_problem", sandbox)
    monkeypatch.setattr("backend.worker.toolchain_runner.verify", ready)
    monkeypatch.setattr("backend.worker.toolchain_runner.runtime_checks", runtime)
    monkeypatch.setattr("backend.worker.toolchain_runner._run", probe)

    async def run():
        await agent.start_generation(payload)
        if mode == "cancel":
            await asyncio.wait_for(coding.wait(), 3)
            await agent.cancel(payload.job_id)
        await asyncio.wait_for(agent.task, 4)
        result = agent.job_status(payload.job_id)
        await agent.close()
        return result

    result = asyncio.run(run())
    assert stopped.is_set() and len(requests) == 1
    assert set(requests[0]) == {"specification", "change", "plan"}
    assert "hidden" not in str(requests) and requests[0]["plan"]["requirements"][0]["id"] == "REQ-001"
    if mode == "cancel":
        assert result["failure_code"] == "cancelled" and not runs
        return
    assert result["status"] == "generated"
    report = result["checks"]["testing"]
    assert "private" not in str(report) and report["usage"] == {"total_tokens": 33}
    if mode == "timeout":
        assert report["cases"] is None and not runs and checks == [1]
    elif mode == "blocked":
        assert not runs and all(c["state"] == "skipped" for c in report["cases"])
    elif mode == "unavailable":
        assert not repairs and all(c["state"] == "unavailable" for c in report["cases"])
    elif mode == "persistent":
        assert runs == SUITE["cases"] * 2 and len(repairs) == 1
        assert report["cases"][0]["state"] == "failed" and report["cases"][0]["failed_step"] == 1
        assert report["cases"][1]["state"] == "passed"
    else:
        assert runs == SUITE["cases"] * 2
        assert len(repairs) == 1 and "独立テスト" in repairs[0]
        assert all(c["state"] == "passed" and not c["failed_step"] for c in report["cases"])
