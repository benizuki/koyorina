import asyncio
import io
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.domain.multi_model import Findings, Plan, Roles
from backend.tests.test_admin_project_view import context, login
from backend.tests.test_codex_generation import BUNDLE, INPUT, settings
from backend.tests.test_generation_api import controller_mock
from backend.worker.agent import Agent, GenerationFromSourceInput

CODER = {"provider": "claude", "model": "claude-sonnet-5"}
REVIEWER = {"provider": "gemini", "model": "gemini-2.5-pro"}
ROLES = {"coder": CODER, "reviewer": REVIEWER}
PATH = "/api/system/generation-roles"
PLAN = {"requirements": [{"statement": "備品名で検索", "acceptance": "検索語を含む備品だけが表示される"}],
        "screens": ["一覧から検索"], "data": [], "apis": ["GET /items で絞り込み"],
        "tasks": ["検索欄を追加", "空欄で全件に戻ることを確認"]}


@pytest.mark.parametrize("planning", [False, True])
@pytest.mark.parametrize("testing", [False, True])
def test_role_settings_and_dispatch(context, controller_mock, planning, testing):
    roles = {**ROLES, "planner": REVIEWER} if planning else ROLES
    if testing:
        roles = {**roles, "tester": REVIEWER}
    client, _ = context
    client.app.state.settings = client.app.state.settings.model_copy(update={
        "claude_enabled": True, "claude_model": CODER["model"], "codex_enabled": False,
        "vertex_project": "test", "vertex_location": "global", "gemini_models": REVIEWER["model"],
    })
    login(client, "admin@example.com")
    assert client.get(PATH).json() == {"roles": None}
    bad = {"roles": {**ROLES, "reviewer": {**REVIEWER, "model": "unknown"}}}
    assert client.put(PATH, json=bad).status_code == 422
    if testing:
        assert client.put(PATH, json={"roles": {**ROLES, "tester": CODER}}).status_code == 422
        assert client.put(PATH, json={"roles": {**ROLES, "tester": bad["roles"]["reviewer"]}}).status_code == 422
    if planning:
        assert client.put(PATH, json={"roles": {**ROLES, "planner": CODER}}).status_code == 422
        assert client.put(PATH, json={"roles": {**ROLES, "planner": bad["roles"]["reviewer"]}}).status_code == 422
    assert client.put(PATH, json={"roles": roles}).json() == {"roles": roles}
    assert client.get(PATH).json() == {"roles": roles}
    login(client, "owner@example.com")
    assert client.put(PATH, json={"roles": None}).status_code == 403
    assert client.get(PATH).status_code == 403
    project = client.post("/api/projects", json=INPUT | {"app_slug": "test-app"}).json()
    url = "/api/projects/" + project["id"]
    assert client.post(url + "/approve", json={"revision": 1}).is_success
    listing = "/api/codex/models?tenant_id=" + project["tenant_id"]
    assert client.get(listing).json()["roles"] == roles
    assert client.post(url + "/generate", json=bad).status_code == 409
    if planning:
        assert client.post(url + "/generate", json={"roles": ROLES}).status_code == 409
    assert client.post(url + "/generate", json={"roles": roles}).status_code == 202
    body = next(call[3] for call in controller_mock["calls"] if call[2] == "/jobs/start")
    assert body["reviewer"] == REVIEWER
    assert body["generator"] == CODER["provider"] and body["model"] == CODER["model"]
    assert body.get("tester") == roles.get("tester")
    assert body.get("planner") == roles.get("planner")
    partial = {}
    if planning:
        partial = {"planning": {**REVIEWER, "usage": {"total_tokens": 23}, "plan": PLAN}}
        controller_mock["report"] = {"checks": partial}
        current = client.post(url + "/jobs/" + body["job_id"] + "/refresh", json={}).json()
        assert current["status"] == "generating" and current["checks"]["planning"] == partial["planning"]
    if testing:
        partial["testing"] = {**REVIEWER, "usage": {"total_tokens": 17},
                              "cases": [{"title": "一覧", "mode": "dom", "state": "passed", "failed_step": None}]}
    report = {**REVIEWER, "usage": {"total_tokens": 19}, "findings": {"issues": []}}
    controller_mock.update(job_status="generated", usage={"total_tokens": 101},
                           report={"checks": {**partial, "ai_review": report}})
    result = client.post(url + "/jobs/" + body["job_id"] + "/refresh", json={}).json()
    assert result.get("checks", {}).get("ai_review") == report, result
    assert result["checks"].get("testing") == partial.get("testing")
    controller_mock.update(job_status="generating", report={}, usage={})
    assert client.post(url + "/messages", json={"text": "検索を追加", "roles": roles}).status_code == 202
    assert controller_mock["calls"][-1][3]["reviewer"] == REVIEWER
    assert controller_mock["calls"][-1][3].get("tester") == roles.get("tester")
    assert controller_mock["calls"][-1][3].get("planner") == roles.get("planner")
    client.app.state.settings = client.app.state.settings.model_copy(update={"claude_enabled": False})
    assert "roles" not in client.get(listing).json()
    login(client, "admin@example.com")
    usage = client.get("/api/ai-usage").json()
    extra = (23 if planning else 0) + (17 if testing else 0)
    assert usage["totals"]["total_tokens"] == 120 + extra
    assert usage["totals"]["tokenized_requests"] == 1
    counts = {item["provider"]: item["total_tokens"] for item in usage["providers"]}
    assert counts["gemini"] == 19 + extra and counts["claude"] == 101
    assert client.put(PATH, json={"roles": None}).json() == {"roles": None}


def test_same_model_even_across_routes_is_rejected():
    with pytest.raises(ValidationError):
        Roles(coder={**REVIEWER, "provider": "openai_compatible"}, reviewer=REVIEWER)


@pytest.mark.parametrize("mode", ["success", "timeout", "off"])
def test_independent_review(tmp_path, monkeypatch, mode):
    agent = Agent(settings(tmp_path))
    payload = GenerationFromSourceInput(job_id=uuid4(), project_id=uuid4(), specification=INPUT,
        generator="gemini", model="gemini-2.5-flash", source_bundle=BUNDLE, instruction="検索を追加\napi_key=hidden",
        reviewer=None if mode == "off" else REVIEWER)
    agent.project_path(payload.project_id).mkdir(parents=True)
    calls = []

    async def edit(request, workspace, progress, **kwargs):
        (workspace / "frontend/src/App.vue").write_text("<template>最新版</template>")
        progress.checks["build"] = "passed"
        return {}

    async def reply(agent, provider, schema, instruction, contents, *, model, usage):
        usage.update(total_tokens=234)
        calls.append((provider, model, contents))
        if mode == "timeout":
            raise TimeoutError("private")
        return schema(issues=["検索ができません。", "api_key=private"])

    async def record(*args, **kwargs):
        return "abc"

    monkeypatch.setattr(agent, "acquire_storage_lock", lambda _: io.BytesIO())
    monkeypatch.setattr(agent, "gemini_phased", edit)
    monkeypatch.setattr("backend.worker.agent.code_history.record", record)
    monkeypatch.setattr("backend.worker.agent.structured_reply", reply)

    async def run():
        await agent.start_generation(payload)
        await agent.task
        result = agent.job_status(payload.job_id)
        await agent.close()
        return result

    result = asyncio.run(run())
    assert result["status"] == "generated" and result["checks"]["build"] == "passed"
    if mode == "off":
        assert not calls and "ai_review" not in result["checks"]
        return
    assert len(calls) == 1 and calls[0][:2] == ("gemini", REVIEWER["model"])
    assert "最新版" in calls[0][2] and "検索を追加" in calls[0][2] and "hidden" not in calls[0][2]
    review = result["checks"]["ai_review"]
    assert review["usage"]["total_tokens"] == 234
    assert review["model"] == REVIEWER["model"] and "private" not in str(review)
    if mode == "timeout":
        assert review["findings"] is None
    else:
        assert review["findings"]["issues"][0] == "検索ができません。"


@pytest.mark.parametrize("schema, answer", [(Findings, {"issues": []}), (Plan, PLAN)])
def test_text_roles_call_gemini_without_tools(monkeypatch, schema, answer):
    from backend.worker.specification_ai import structured_reply

    class Client:
        async def __aenter__(self):
            return SimpleNamespace(models=self)

        async def __aexit__(self, *_):
            pass

        async def generate_content(self, *, model, config, contents):
            assert model == REVIEWER["model"] and contents == "excerpt"
            assert not config.tools and config.response_mime_type == "application/json"
            return SimpleNamespace(text=json.dumps(answer), usage_metadata=SimpleNamespace(total_token_count=77))

    monkeypatch.setattr("backend.worker.gemini_agent.configured_client", lambda: SimpleNamespace(aio=Client()))
    usage = {}
    result = asyncio.run(structured_reply(SimpleNamespace(settings=None), "gemini", schema,
                                         "review", "excerpt", model=REVIEWER["model"], usage=usage))
    assert result.model_dump() == answer and usage == {"total_tokens": 77}


@pytest.mark.parametrize("mode", ["ok", "timeout", "invalid", "coding_failed", "cancelled"])
def test_plan_is_shared_without_giving_planner_source_access(tmp_path, monkeypatch, mode):
    agent = Agent(settings(tmp_path))
    payload = GenerationFromSourceInput(job_id=uuid4(), project_id=uuid4(), specification=INPUT,
        generator="gemini", model="gemini-2.5-flash", source_bundle=BUNDLE, instruction="検索を追加\napi_key=hidden",
        planner=REVIEWER, reviewer=REVIEWER)
    agent.project_path(payload.project_id).mkdir(parents=True)
    calls = []
    coding = asyncio.Event()
    intermediate = []
    notes = []

    async def reply(agent, provider, schema, instruction, contents, *, model, usage):
        calls.append((schema, json.loads(contents), model))
        if schema is Plan:
            usage["total_tokens"] = 100
            if mode == "timeout":
                raise TimeoutError("private")
            if mode == "invalid":
                return schema(**{**PLAN, "tasks": ["api_key=private"]})
            return schema(**PLAN)
        return schema(issues=[])

    async def edit(request, workspace, progress, **kwargs):
        intermediate.append(agent.job_status(request.job_id))
        notes.append(kwargs["notes"])
        if mode == "cancelled":
            coding.set()
            await asyncio.Future()
        if mode == "coding_failed":
            raise RuntimeError("coding failed")
        return {}

    async def record(*args, **kwargs):
        return "abc"

    monkeypatch.setattr(agent, "acquire_storage_lock", lambda _: io.BytesIO())
    monkeypatch.setattr(agent, "gemini_phased", edit)
    monkeypatch.setattr("backend.worker.agent.code_history.record", record)
    monkeypatch.setattr("backend.worker.agent.structured_reply", reply)

    async def run():
        await agent.start_generation(payload)
        if mode == "cancelled":
            await asyncio.wait_for(coding.wait(), timeout=3)
            assert (await agent.cancel(payload.job_id))["failure_code"] == "cancelled"
        await agent.task
        result = agent.job_status(payload.job_id)
        await agent.close()
        return result

    result = asyncio.run(run())
    assert calls[0][0] is Plan and calls[0][2] == REVIEWER["model"]
    assert set(calls[0][1]) == {"specification", "change"}
    assert "検索を追加" in calls[0][1]["change"] and "hidden" not in str(calls)
    assert intermediate[0]["status"] == "generating"
    planning = result["checks"]["planning"]
    assert planning == intermediate[0]["checks"]["planning"]
    assert planning["usage"] == {"total_tokens": 100}
    assert "private" not in str(result) + notes[0]
    if mode in {"coding_failed", "cancelled"}:
        assert result["status"] == "failed" and planning["plan"] == PLAN and len(calls) == 1
        return
    assert result["status"] == "generated" and len(calls) == 2 and calls[1][0] is Findings
    if mode == "ok":
        assert planning["plan"] == PLAN
        assert calls[1][1]["plan"]["requirements"][0]["id"] == "REQ-001"
        assert json.dumps(calls[1][1]["plan"], ensure_ascii=False) in notes[0]
    else:
        assert planning["plan"] is None and "plan" not in calls[1][1] and not notes[0]


def test_planner_cannot_add_unbounded_or_empty_plan_items():
    for changes in ({"tasks": []}, {"requirements": []}, {"screens": ["a" * 241]}, {"apis": ["  "]},
                    {"data": ["test@example.com"]}, {"commands": ["unexpected"]}):
        with pytest.raises(ValidationError):
            Plan.model_validate({**PLAN, **changes})


def test_codex_assistants_settings_and_dispatch(context, controller_mock, monkeypatch):
    client, _ = context
    client.app.state.settings = client.app.state.settings.model_copy(update={
        "codex_enabled": True, "codex_controller_url": "http://localhost:8091",
        "claude_enabled": True, "claude_model": CODER["model"]})
    codex = {"provider": "codex", "model": "gpt-test"}
    assistants = dict.fromkeys(("planner", "tester", "reviewer", "security"), codex)

    async def catalog(settings, user_id, method, path, **kwargs):
        assert path == "/models"
        return {"models": [{"provider": "codex", "id": name} for name in ("gpt-test", "gpt-other")]}

    monkeypatch.setattr("backend.api.codex.controller", catalog)
    login(client, "admin@example.com")
    assert client.put(PATH, json={"roles": {"coder": codex, **assistants}}).status_code == 422
    for coder in ({**codex, "model": "gpt-other"}, CODER):
        roles = {"coder": coder, **assistants}
        assert client.put(PATH, json={"roles": roles}).json() == {"roles": roles}
        assert client.get(PATH).json()["roles"] == roles
    login(client, "owner@example.com")
    project = client.post("/api/projects", json=INPUT | {"app_slug": "test-app"}).json()
    url = "/api/projects/" + project["id"]
    assert client.post(url + "/approve", json={"revision": 1}).is_success
    controller_mock["status"] = "disconnected"
    assert client.post(url + "/generate", json={"roles": roles}).status_code == 409
    assert not any(call[2] == "/jobs/start" for call in controller_mock["calls"])
    controller_mock["status"] = "connected"
    assert client.post(url + "/generate", json={"roles": roles}).status_code == 202
    body = next(call[3] for call in controller_mock["calls"] if call[2] == "/jobs/start")
    assert body["generator"] == "claude" and all(body[k] == codex for k in assistants)


def test_codex_text_roles_use_separate_threads_and_report_usage(tmp_path):
    from backend.tests.test_codex_generation import FakeBridge
    from backend.tests.test_independent_tests import SUITE

    responses = iter([PLAN, SUITE, {"issues": []}, {"flags": []}])
    threads = []

    class TextBridge(FakeBridge):
        def __init__(self, *args, **kwargs):
            assert not kwargs.get("working_directory")
            super().__init__(*args, **kwargs)

        async def call(self, method, params):
            if method == "thread/start":
                threads.append(params["model"])
                return {"thread": {"id": "text"}}
            if method == "turn/start":
                for n in (3, 10):
                    await self.notifications.put({"method": "thread/tokenUsage/updated", "params": {
                        "tokenUsage": {"total": {"inputTokens": n, "outputTokens": 2, "totalTokens": n + 2}}}})
                await self.notifications.put({"method": "item/completed", "params": {
                    "item": {"type": "agentMessage", "text": json.dumps(next(responses))}}})
                await self.notifications.put({"method": "turn/completed", "params": {
                    "turn": {"id": "turn", "status": "completed"}}})
                return {"turn": {"id": "turn"}}
            return await super().call(method, params)

    roles = {key: {"provider": "codex", "model": "gpt-" + key}
             for key in ("planner", "tester", "reviewer", "security")}
    request = GenerationFromSourceInput(job_id=uuid4(), project_id=uuid4(), specification=INPUT,
        generator="gemini", source_bundle=BUNDLE, instruction="検索", **roles)
    progress = SimpleNamespace(record=lambda *args, **kwargs: None)

    async def run():
        agent = Agent(settings(tmp_path), bridge_factory=TextBridge)
        try:
            result = await agent.create_plan(request, progress)
            assert result.plan and result.usage["total_tokens"] == 12
            suite, tests = await agent.create_tests(request, progress, result.plan)
            assert suite and tests.usage["input_tokens"] == 10
            for security in (False, True):
                report = await agent.independent_review(request, request.source_bundle, progress,
                                                        result.plan, security=security)
                assert report["findings"] is not None and report["usage"]["output_tokens"] == 2
        finally:
            await agent.close()

    asyncio.run(run())
    assert threads == [role["model"] for role in roles.values()]
