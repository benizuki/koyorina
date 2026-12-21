import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.domain.multi_model import Roles, Selection
from backend.tests.test_admin_project_view import context, login
from backend.tests.test_automatic_generation import AUTO, FLASH
from backend.tests.test_codex_generation import BUNDLE, INPUT, settings
from backend.tests.test_generation_api import controller_mock
from backend.tests.test_multi_model import CODER, PATH, REVIEWER
from backend.worker import agent as worker
from backend.worker.agent import Agent, GenerationFromSourceInput

QUALITY = {"provider": "claude", "model": "claude-opus-5-5"}


def test_effort_requires_an_assigned_role():
    assert "efforts" not in Roles(coder=CODER, reviewer=REVIEWER).model_dump()
    with pytest.raises(ValidationError):
        Roles(coder=CODER, reviewer=REVIEWER, efforts={"security": "high"})


@pytest.mark.parametrize("case", ["standard", "quality", "automatic", "manual"])
def test_configured_efforts_are_saved_and_dispatched(context, controller_mock, case):
    client, _ = context
    client.app.state.settings = client.app.state.settings.model_copy(update={
        "claude_enabled": True, "claude_model": CODER["model"], "codex_enabled": False,
        "vertex_project": "test", "vertex_location": "global", "gemini_models": REVIEWER["model"] + "," + FLASH["model"]})
    automatic = case in {"automatic", "manual"}
    roles = {"coder": CODER, "reviewer": FLASH, "security": FLASH,
             "efforts": {"coder": "medium", "security": "high"}}
    if automatic:
        roles["automatic"] = AUTO
    else:
        roles["quality_coder"] = QUALITY
        roles["efforts"]["quality_coder"] = "xhigh"
    login(client, "admin@example.com")
    # Gemini Heliumにxhighは無い。使えない深さは保存させない。
    bad = {**roles, "efforts": {**roles["efforts"], "security": "xhigh"}}
    assert client.put(PATH, json={"roles": bad}).status_code == 422
    assert client.put(PATH, json={"roles": roles}).json()["roles"]["efforts"] == roles["efforts"]
    login(client, "owner@example.com")
    project = client.post("/api/projects", json=INPUT | {"app_slug": "test-app"}).json()
    url = "/api/projects/" + project["id"]
    assert client.post(url + "/approve", json={"revision": 1}).is_success
    request = {"manual_coder": CODER} if case == "manual" else {} if automatic else {"roles": roles, "mode": case}
    response = client.post(url + "/generate", json=request)
    assert response.status_code == 202, response.text
    body = next(c[3] for c in controller_mock["calls"] if c[2] == "/jobs/start")
    if case == "automatic":
        assert body["role_efforts"] == {"coder": "medium", "security": "high"} and not body["effort"]
    else:
        assert body["role_efforts"] == {"security": "high"}
        # 開発チャットで実装モデルを手動で選んだときは、そこでの指定（ここではモデル既定）に従う。
        assert (body["effort"] or "") == {"standard": "medium", "quality": "xhigh", "manual": ""}[case]


@pytest.mark.parametrize("requested", ["", "max"])
def test_selection_keeps_configured_efforts(tmp_path, monkeypatch, requested):
    async def reply(agent, provider, schema, instruction, contents, *, model, usage):
        return Selection(coder=0, reviewer=1, coder_effort="low", reviewer_effort="low", reason="general")

    monkeypatch.setattr("backend.worker.agent.structured_reply", reply)
    payload = GenerationFromSourceInput(
        job_id=uuid4(), project_id=uuid4(), specification=INPUT, source_bundle=BUNDLE, generator="claude",
        model=CODER["model"], mode="auto", automatic=AUTO, reviewer=REVIEWER, security=FLASH, effort=requested,
        role_efforts={"coder": "high", "reviewer": "xhigh", "security": "high"},
        effort_options={"claude:" + CODER["model"]: ["low", "medium", "high", "max"],
                        "gemini:" + REVIEWER["model"]: ["low", "medium"], "gemini:gemini-helium": ["low", "medium", "high"]})

    async def run():
        agent = Agent(settings(tmp_path))
        agent.project_path(payload.project_id).mkdir(parents=True)
        try:
            return await agent.select_team(payload, SimpleNamespace(record=lambda *a, **k: None))
        finally:
            await agent.close()

    selected, report = asyncio.run(run())
    # 依頼者の指定が最優先。選ばれたモデルが対応しない深さ（レビューのxhigh）は自動に戻す。
    assert selected.effort == (requested or "high")
    assert report.efforts == {"coder": requested or "high", "reviewer": "low", "security": "high"}


def test_deeper_thinking_gets_more_time(tmp_path, monkeypatch):
    waits = []
    original = asyncio.timeout
    monkeypatch.setattr(worker.asyncio, "timeout", lambda seconds: waits.append(seconds) or original(seconds))

    async def reply(*args, **kwargs):
        return "ok"

    monkeypatch.setattr("backend.worker.agent.structured_reply", reply)

    async def run():
        agent = Agent(settings(tmp_path))
        role = SimpleNamespace(provider="gemini", model="m")
        try:
            waits.clear()
            for level in ({}, {"effort": "medium"}, {"effort": "high"}, {"effort": "max"}):
                await agent.ask(role, None, "", "", usage={}, timeout=120, **level)
            return list(waits)
        finally:
            await agent.close()

    assert asyncio.run(run()) == [120, 120, 240, 480]
