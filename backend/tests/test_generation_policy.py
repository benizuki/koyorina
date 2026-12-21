import asyncio
import io
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException

from backend.domain import generation_policy as policy
from backend.domain.generation import CodeBundle
from backend.domain.multi_model import Findings, Plan
from backend.domain.security_review import Reply
from backend.tests.test_admin_project_view import context, login
from backend.tests.test_codex_generation import INPUT, BUNDLE, settings
from backend.tests.test_generation_api import controller_mock
from backend.tests.test_multi_model import PATH, PLAN, REVIEWER, ROLES, CODER
from backend.tests.test_security_review import ISSUE
from backend.worker.agent import Agent, GenerationFromSourceInput


def test_security_summary_never_contains_matching_values():
    bundle = CodeBundle.model_validate(BUNDLE)
    secret = "sk-" + "x" * 50
    bundle.files[-1].content = f'<template><p v-html="body" /></template> <!-- {secret} -->'
    result = policy.inspect(bundle)
    assert set(result.flags) == {"credential", "raw_html", "forward_auth"}
    assert secret not in result.model_dump_json()


@pytest.mark.parametrize("mode, quality", [("auto", True), ("fast", False)])
def test_dispatch_policy_and_approval(context, controller_mock, mode, quality):
    client, _ = context
    client.app.state.settings = client.app.state.settings.model_copy(update={
        "claude_enabled": True, "claude_model": CODER["model"], "codex_enabled": False,
        "vertex_project": "test", "vertex_location": "global", "gemini_models": REVIEWER["model"],
    })
    other = {"provider": "claude", "model": "claude-opus-5-5"}
    roles = {**ROLES, "quality_coder": other, "planner": REVIEWER, "tester": REVIEWER,
             "security": REVIEWER, "approve_plan": True, "auto_repair": True}
    login(client, "admin@example.com")
    assert client.put(PATH, json={"roles": roles}).is_success
    login(client, "owner@example.com")
    project = client.post("/api/projects", json={"app_slug": "test-app", **INPUT, "requirements": [f"要件{i}" for i in range(6)]}).json()
    url = "/api/projects/" + project["id"]
    assert client.post(url + "/approve", json={"revision": 1}).is_success
    assert client.post(url + "/generate", json={"roles": roles, "mode": mode}).status_code == 202
    body = next(call[3] for call in controller_mock["calls"] if call[2] == "/jobs/start")
    assert body["model"] == (other if quality else CODER)["model"]
    assert body["approve_plan"] and body["auto_repair"] == quality
    assert ("tester" in body) == quality
    assert body["security"] == REVIEWER and body["planner"] == REVIEWER
    route = url + "/jobs/" + body["job_id"]
    assert client.post(route + "/approve-plan", json={}).status_code == 409
    controller_mock["report"] = {"checks": {"execution": {"approval": "waiting"},
                                           "planning": {**REVIEWER, "plan": PLAN}}}
    assert client.post(route + "/refresh", json={}).json()["checks"]["execution"]["approval"] == "waiting"
    assert client.post(route + "/approve-plan", json={}).is_success
    assert controller_mock["calls"][-1][2].endswith("/approve-plan")


@pytest.mark.parametrize("mode", ["success", "rollback", "failed_plan", "limit", "missing", "cancel", "repair_limit", "review_limit"])
def test_review_cycle_and_costs(tmp_path, monkeypatch, mode):
    agent = Agent(settings(tmp_path))
    rate = {"input": 1000, "output": 2000}
    budget = {"repair_limit": 0.5, "limit": 0.1, "review_limit": 0.5}.get(mode, 10)
    payload = GenerationFromSourceInput(job_id=uuid4(), project_id=uuid4(), specification=INPUT,
        generator="gemini", model="gemini-2.5-flash", source_bundle=BUNDLE, instruction="検索を追加",
        planner=REVIEWER, reviewer=REVIEWER, security=REVIEWER, approve_plan=True, auto_repair=True,
        pricing={"rates": {"gemini:gemini-2.5-flash": rate, "gemini:gemini-2.5-pro": rate}, "budget": budget})
    agent.project_path(payload.project_id).mkdir(parents=True)
    requests, turns = [], []
    counts = {"total_tokens": 200, "input_tokens": 100, "output_tokens": 100}

    async def reply(agent, provider, schema, instruction, contents, *, model, usage):
        requests.append(schema)
        if mode != "missing":
            usage.update(counts)
        if schema is Plan:
            if mode == "failed_plan":
                raise ValueError("invalid")
            return Plan(**PLAN)
        if schema is Reply:
            return schema(issues=[ISSUE, ISSUE | {"severity": "low", "problem": "軽微な点"}] if len(turns) == 1 else [])
        return schema(issues=["検索欄がありません"] if len(turns) == 1 else [])

    async def code(request, workspace, progress, notes, **kwargs):
        turns.append(notes)
        if mode == "repair_limit":
            from backend.worker import usage_meter
            usage_meter.charge(counts)

            async def unavailable(*args, **kwargs):
                return ["missing dependency"]

            async def repair(*args):
                pytest.fail("repair started after exceeding budget")

            monkeypatch.setattr("backend.worker.agent.toolchain_runner.sandbox_problem", clear)
            monkeypatch.setattr(agent, "prepare_dependencies", unavailable)
            await agent.verify_and_repair(request, workspace, progress, repair=repair)
        progress.checks["build"] = "failed" if mode == "rollback" and len(turns) > 1 else "passed"
        (workspace / "frontend/src/App.vue").write_text(f"<template>版{len(turns)}</template>")
        return counts

    async def clear(*args):
        return ""

    async def record(*args, **kwargs):
        return "abc"

    monkeypatch.setattr(agent, "acquire_storage_lock", lambda _: io.BytesIO())
    monkeypatch.setattr(agent, "gemini_phased", code)
    monkeypatch.setattr("backend.worker.agent.code_history.record", record)
    monkeypatch.setattr("backend.worker.agent.structured_reply", reply)

    async def run():
        await agent.start_generation(payload)
        await asyncio.sleep(0)
        if mode not in {"failed_plan", "missing", "limit"}:
            assert not turns and agent.job_status(payload.job_id)["checks"]["execution"]["approval"] == "waiting"
            with pytest.raises(HTTPException):
                agent.approve_plan(uuid4())
            if mode == "cancel":
                await agent.cancel(payload.job_id)
            else:
                agent.approve_plan(payload.job_id)
                with pytest.raises(HTTPException):
                    agent.approve_plan(payload.job_id)
        await asyncio.wait_for(agent.task, 3)
        result = agent.job_status(payload.job_id)
        await agent.close()
        return result

    result = asyncio.run(run())
    execution = result["checks"]["execution"]
    if mode in {"failed_plan", "limit", "missing", "cancel"}:
        assert not turns and result["status"] == "failed"
        assert execution["limited"] == (mode in {"limit", "missing"})
        return
    assert result["status"] == "generated" and execution["approval"] == "approved"
    if mode in {"review_limit", "repair_limit"}:
        assert execution["limited"] and requests == [Plan] and len(turns) == 1
        return
    assert len(turns) == 2 and "検索欄がありません" in turns[1]
    assert "他人のデータを読めます" in turns[1] and "軽微な点" not in turns[1]
    bundle = json.loads((agent.job_path(payload.job_id) / "bundle.json").read_text())
    assert result["checks"]["build"] == "passed"
    if mode == "rollback":
        assert execution["repair"] == "failed" and "版1" in str(bundle)
        assert "版1" in (agent.workspace_path(payload.project_id) / "frontend/src/App.vue").read_text()
    else:
        assert execution["repair"] == "applied" and "版2" in str(bundle)
        assert requests == [Plan, Reply, Findings, Reply, Findings]
        assert result["checks"]["ai_review"]["findings"]["issues"] == []
        assert sum(execution["costs"].values()) == pytest.approx(2.1)


def test_cached_input_uses_its_own_rate():
    counts = {"input_tokens": 1_000_000, "output_tokens": 100_000, "cached_tokens": 900_000}
    assert policy.Rate(input=500, output=2000).cost(counts) == pytest.approx(700)
    assert policy.Rate(input=500, output=2000, cached=25).cost(counts) == pytest.approx(50 + 22.5 + 200)
    assert policy.Rate(input=500, output=2000, cached=0).cost(counts) == pytest.approx(250)
    # 以前に保存した単価は、形を変えずに読める。
    assert policy.Rate(input=1, output=2).model_dump() == {"input": 1, "output": 2}


def test_gemini_thinking_is_counted_as_output():
    from types import SimpleNamespace
    from backend.worker.gemini_generation import usage_of
    usage = usage_of(SimpleNamespace(prompt_token_count=100, candidates_token_count=20, thoughts_token_count=30,
                                     total_token_count=150))
    assert usage == {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150}


def test_review_reads_long_files_when_everything_fits():
    from types import SimpleNamespace
    from backend.domain.multi_model import context as review_context
    from backend.domain.source_specification import fair_limit

    files = [SimpleNamespace(path=f"backend/m{i}.py", content="x = 1\n") for i in range(20)]
    files.append(SimpleNamespace(path="backend/main.py", content="y = 2\n" * 8000 + "END = 1"))
    payload = GenerationFromSourceInput(job_id=uuid4(), project_id=uuid4(), specification=INPUT, source_bundle=BUNDLE)
    text, shortened = review_context(payload, SimpleNamespace(files=files))
    assert shortened == 0 and "END = 1" in text
    # 収まらないときは、短いファイルを残して長いものだけを切る。
    assert fair_limit([10, 100, 100], 110) == 50 and fair_limit([], 10) == 0
