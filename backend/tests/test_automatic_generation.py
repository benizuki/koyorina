import asyncio
import io
import json
from uuid import uuid4

import pytest

from backend.domain.multi_model import Findings, Roles, Selection, automatic_effort
from backend.tests.test_admin_project_view import context, login
from backend.tests.test_codex_generation import BUNDLE, INPUT, settings
from backend.tests.test_generation_api import controller_mock
from backend.tests.test_multi_model import CODER, PATH, REVIEWER
from backend.worker.agent import Agent, GenerationFromSourceInput

FLASH = {"provider": "gemini", "model": "gemini-helium"}
AUTO = {"selector": REVIEWER, "candidates": [CODER, REVIEWER, FLASH]}
CONFIG = {"coder": CODER, "reviewer": REVIEWER, "automatic": AUTO}


def test_restrict_candidates_and_fallbacks():
    roles = Roles(**CONFIG, planner=REVIEWER, tester=REVIEWER, security=REVIEWER, approve_plan=True)
    options = [{"id": m["model"], "provider": m["provider"]} for m in (FLASH, REVIEWER)]
    assert roles.restricted(options[:1]) is None
    visible = roles.restricted(options)
    # 審査に設定したモデルは、既定の実装が使えなくても実装へ回さない。
    assert visible.coder.model == FLASH["model"]
    assert all(role.model == REVIEWER["model"] for role in visible.assistants())
    assert visible.approve_plan and len(visible.automatic.candidates) == 2


@pytest.mark.parametrize("manual", [True, False])
def test_assignment_is_enforced_by_server(context, controller_mock, manual):
    client, _ = context
    client.app.state.settings = client.app.state.settings.model_copy(update={
        "claude_enabled": True, "claude_model": CODER["model"], "codex_enabled": False,
        "vertex_project": "test", "vertex_location": "global", "gemini_models": REVIEWER["model"] + "," + FLASH["model"],
    })
    login(client, "admin@example.com")
    assert client.put(PATH, json={"roles": {**CONFIG, "coder": {"provider": "codex", "model": "other"}}}).status_code == 422
    response = client.put(PATH, json={"roles": CONFIG})
    assert response.is_success, response.text
    login(client, "owner@example.com")
    project = client.post("/api/projects", json=INPUT | {"app_slug": "test-app"}).json()
    url = "/api/projects/" + project["id"]
    assert client.post(url + "/approve", json={"revision": 1}).is_success
    listing = client.get("/api/codex/models?tenant_id=" + project["tenant_id"]).json()
    assert listing["automatic"] and listing["roles"] == CONFIG
    assert client.post(url + "/generate", json={"manual_coder": {"provider": "codex", "model": "gpt-test"}}).status_code == 409
    request = {"manual_coder": FLASH, "roles": CONFIG} if manual else {"provider": "codex", "mode": "fast"}
    assert client.post(url + "/generate", json={"manual_coder": FLASH, "effort": "max"}).status_code == 422
    assert client.post(url + "/generate", json={"effort": "ultra"}).status_code == 422
    request["effort"] = "minimal"
    response = client.post(url + "/generate", json=request)
    assert response.status_code == 202, response.text
    body = next(c[3] for c in controller_mock["calls"] if c[2] == "/jobs/start")
    assert body["model"] == FLASH["model"] and body["effort"] == "minimal"
    assert body["reviewer"] == REVIEWER
    if manual:
        assert body["model"] == FLASH["model"] and "automatic" not in body
    else:
        assert body["automatic"] == AUTO and body["mode"] == "auto"
        assert body["effort_options"]["gemini:gemini-helium"] == ["minimal", "low", "medium", "high"]
        assert body["effort_options"]["claude:" + CODER["model"]] == ["low", "medium", "high", "xhigh", "max"]
        controller_mock["report"] = {"checks": {"selection": {**REVIEWER, "reason": "ui",
                                                  "coder": FLASH, "reviewer": REVIEWER, "efforts": {"coder": "minimal"}}}}
        job = client.post(url + "/jobs/" + body["job_id"] + "/refresh", json={}).json()
        assert job["effort"] == "minimal"
        assert job["model"] == FLASH["model"] and job["provider"] == "gemini"


@pytest.mark.parametrize("case", ["selected", "invalid", "same", "timeout", "limit", "pinned", "unsupported"])
def test_automatic_generation(tmp_path, monkeypatch, case):
    agent = Agent(settings(tmp_path).model_copy(update={"claude_enabled": True}))
    pricing = {"rates": {m["provider"] + ":" + m["model"]: {"input": 1000, "output": 2000}
                         for m in AUTO["candidates"]}, "budget": 0.1 if case == "limit" else 10}
    payload = GenerationFromSourceInput(job_id=uuid4(), project_id=uuid4(), specification=INPUT,
        source_bundle=BUNDLE, instruction="検索を追加", generator="claude", model=CODER["model"],
        mode="auto", automatic=AUTO, reviewer=REVIEWER, pricing=pricing,
        effort="high" if case == "pinned" else "",
        effort_options={"gemini:gemini-helium": ["low", "high"], "claude:" + CODER["model"]: ["low", "medium", "high", "max"]})
    agent.project_path(payload.project_id).mkdir(parents=True)
    calls, levels = [], []
    counts = {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150}

    async def reply(agent, provider, schema, instruction, contents, *, model, usage, effort=""):
        levels.append(effort)
        calls.append(model)
        usage.update(counts)
        if schema is Selection:
            assert len(json.loads(contents)["candidates"]) == 3
            if case == "timeout":
                raise TimeoutError
            return Selection(coder=-1 if case == "invalid" else 2, reviewer=2 if case == "same" else 0,
                             coder_effort="max" if case == "unsupported" else "low", reviewer_effort="max", reason="ui")
        assert schema is Findings
        return Findings(issues=[])

    async def implement(request, workspace, progress, **kwargs):
        levels.append(request.effort)
        calls.append(request.model)
        return counts

    async def record(*args, **kwargs):
        return "abc"

    monkeypatch.setattr(agent, "acquire_storage_lock", lambda _: io.BytesIO())
    monkeypatch.setattr(agent, "gemini_phased", implement)
    monkeypatch.setattr(agent, "claude_phased", implement)
    monkeypatch.setattr("backend.worker.agent.code_history.record", record)
    monkeypatch.setattr("backend.worker.agent.structured_reply", reply)

    async def run():
        await agent.start_generation(payload)
        await agent.task
        await agent.close()
        return agent.job_status(payload.job_id)

    result = asyncio.run(run())
    execution = result["checks"]["execution"]
    assert execution["costs"]["selection"] == pytest.approx(0.2)
    if case == "limit":
        assert calls == [REVIEWER["model"]] and execution["limited"] and result["status"] == "failed"
        return
    assert result["status"] == "generated"
    selected = case in {"selected", "pinned", "unsupported"}
    expected = "high" if case == "pinned" else "low"
    assert levels == ["", expected, "low" if selected else ""]
    assert result["checks"]["selection"]["efforts"].get("coder", "") == expected
    coder, reviewer = (FLASH, CODER) if selected else (CODER, REVIEWER)
    assert calls == [REVIEWER["model"], coder["model"], reviewer["model"]]
    assert result["checks"]["selection"]["coder"] == coder
    assert result["checks"]["selection"]["reason"] == ("ui" if selected else None)


def test_automatic_effort_is_independent_per_role():
    decision = Selection(coder=0, reviewer=1, reason="security", coder_effort="high",
                         reviewer_effort="high", planner_effort="medium", security_effort="ultra",
                         high_exceptions=[{"role": "coder", "reason": "access_control"}])
    supported = ["minimal", "low", "medium", "high", "ultra"]
    assert automatic_effort("coder", supported, decision) == "high"
    assert automatic_effort("planner", supported, decision) == "medium"
    for role in ("reviewer", "tester"):
        assert automatic_effort(role, supported, decision) == "low"
    # 審査だけは、選定が浅いレベルを返しても medium を下回らない。
    assert automatic_effort("security", supported, decision) == "medium"
    assert automatic_effort("security", ["low", "high"], None) == "high"
    assert automatic_effort("security", ["low"], None) == "low"


def test_security_model_is_pinned_in_automatic_mode():
    from types import SimpleNamespace
    from backend.domain.multi_model import TextModel, selected_team

    security = TextModel(**REVIEWER)
    payload = SimpleNamespace(automatic=Roles(**CONFIG).automatic, reviewer=security, planner=None, tester=None,
                              security=security, effort="", effort_options={})
    # 他の担当は選定に従い、審査は設定のまま。
    team = selected_team(payload, Selection(coder=0, reviewer=2, reason="cost"))
    assert team["security"] == security and team["reviewer"].model == FLASH["model"]
    # 審査のモデルを実装に選んだ答えは採用しない（既定の担当に戻る）。
    with pytest.raises(ValueError):
        selected_team(payload, Selection(coder=1, reviewer=0, reason="cost"))


def test_unavailable_coder_does_not_displace_security_model():
    roles = Roles(coder=CODER, reviewer=FLASH, security=REVIEWER, automatic=AUTO)
    visible = roles.restricted([{"id": m["model"], "provider": m["provider"]} for m in (REVIEWER, FLASH)])
    assert visible.coder.model == FLASH["model"] and visible.security.model == REVIEWER["model"]


@pytest.mark.parametrize(("supported", "expected"), [
    (["high", "medium", "minimal", "low"], "low"),
    (["minimal", "medium"], "minimal"),
    (["medium", "high"], "medium"),
    (["high", "max"], None),
    ([], None),
])
def test_automatic_effort_fallback(supported, expected):
    assert automatic_effort("coder", supported, None) == expected
