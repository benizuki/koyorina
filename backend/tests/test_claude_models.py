"""Claude の選べるモデル。APIキーなら Anthropic の一覧、取れなければ用意した候補を出す。"""
from types import SimpleNamespace

import httpx
import pytest
from pydantic import SecretStr

from backend.core import claude_models
from backend.domain import system_llm, tenant_llm
from backend.tests.test_api import context  # noqa: F401

KEY = "sk-ant-test-only"
yes, no = {"supported": True}, {"supported": False}
FULL = {"supported": True, **{level: yes for level in claude_models.EFFORTS}}


def settings(**values):
    return SimpleNamespace(**{"claude_backend": "api_key", "claude_model": "claude-sonnet-5",
                              "claude_api_key": SecretStr(KEY), **values})


def item(name, effort=FULL, **values):
    return {"id": name, "capabilities": {"effort": effort}, "lifecycle": "active", **values}


@pytest.fixture
def anthropic(monkeypatch):
    """応答を差し替えられる偽の一覧API。呼ばれた要求も覚える。"""
    state = SimpleNamespace(requests=[], status=200, body={"data": [item("claude-opus-9"), item("claude-sonnet-5")]},
                            now=1000.0)

    def handle(request):
        state.requests.append(request)
        return httpx.Response(state.status, json=state.body)
    real = httpx.Client
    monkeypatch.setattr(claude_models.httpx, "Client",
                        lambda **kwargs: real(transport=httpx.MockTransport(handle), **kwargs))
    monkeypatch.setattr(claude_models.time, "monotonic", lambda: state.now)
    monkeypatch.setattr(claude_models, "_cache", {})
    return state


def test_new_models_appear_with_the_efforts_they_support(anthropic):
    anthropic.body = {"data": [
        item("claude-opus-9"), item("claude-old", {**FULL, "xhigh": None, "max": no}),
        item("claude-plain", no), item("claude-gone", lifecycle="retired"), item("Bad Name"),
        {"id": "claude-unknown", "capabilities": None}]}
    found = {o["id"]: o for o in claude_models.options(settings(claude_model="claude-opus-9"))}
    assert list(found) == ["claude-opus-9", "claude-old", "claude-plain", "claude-unknown"]
    assert found["claude-opus-9"]["efforts"] == list(claude_models.EFFORTS)
    assert found["claude-old"]["efforts"] == ["low", "medium", "high"]
    assert found["claude-plain"]["efforts"] == [] and found["claude-plain"]["default_effort"] == ""
    request = anthropic.requests[0]
    assert request.headers["x-api-key"] == KEY and KEY not in str(request.url)
    assert request.url.host == "api.anthropic.com"


def test_the_configured_model_comes_first_even_when_it_is_not_listed(anthropic):
    assert [o["id"] for o in claude_models.options(settings(claude_model="claude-typed"))] == [
        "claude-typed", "claude-opus-9", "claude-sonnet-5"]


def test_the_list_is_reused_and_survives_a_later_failure(anthropic):
    for _ in range(3):
        claude_models.listing(settings())
    assert len(anthropic.requests) == 1
    # 別のキーの一覧は使わない。
    claude_models.listing(settings(claude_api_key=SecretStr("sk-ant-other")))
    assert len(anthropic.requests) == 2
    anthropic.now += claude_models.KEEP_SECONDS
    anthropic.status = 500
    models, source = claude_models.listing(settings())
    assert "claude-opus-9" in models and source == "api"


@pytest.mark.parametrize("status, body", [(401, {}), (200, {"data": []}), (200, []), (200, {"data": ["x"]}),
                                          (200, {"data": [{"id": "claude-x", "capabilities": "x"}]})])
def test_a_failure_falls_back_and_is_retried_later(anthropic, caplog, status, body):
    good = anthropic.body
    anthropic.status, anthropic.body = status, body
    found = claude_models.candidates(settings())
    assert found["source"] == "failed" and "claude-opus-5-6" in found["models"]
    assert KEY not in caplog.text
    claude_models.listing(settings())
    assert len(anthropic.requests) == 1  # 失敗の直後は続けて問い合わせない
    anthropic.now += claude_models.RETRY_SECONDS
    anthropic.status, anthropic.body = 200, good
    assert claude_models.listing(settings())[1] == "api"


def test_vertex_and_a_missing_key_use_the_builtin_list_without_a_request(anthropic):
    for current in (settings(claude_backend="vertex"), settings(claude_api_key=SecretStr(""))):
        models, source = claude_models.listing(current)
        assert source == "builtin" and {"claude-opus-5-6", "claude-sonnet-5-6"} <= set(models)
    assert anthropic.requests == []


def test_saved_keys_reach_the_settings_and_tenants_replace_them():
    secret = "test-secret-key-0123456789-0123456789"

    def stored(key):
        payload = system_llm.ClaudeInput(enabled=True, backend="api_key", model="claude-sonnet-5", api_key=key)
        return system_llm.apply(None, payload, secret, key_required=True)
    update = system_llm.overrides({"claude": stored(KEY)}, secret)
    assert update["claude_api_key"].get_secret_value() == KEY and KEY not in repr(update)
    tenant = tenant_llm.overrides({"claude": stored("sk-ant-tenant")}, secret)
    assert tenant["claude_api_key"].get_secret_value() == "sk-ant-tenant"


def test_candidates_are_for_administrators_only(context, monkeypatch):  # noqa: F811
    from sqlalchemy import select
    from backend.core.db import Tenant
    from backend.tests.test_api import login
    client, sessions = context
    login(client)
    with sessions() as db:
        tenant_id = db.scalar(select(Tenant.id))
    paths = ["/api/system/llm/claude/models", f"/api/tenants/{tenant_id}/llm/claude/models"]
    for path in paths:
        assert "claude-opus-5-6" in client.get(path).json()["models"]
    login(client, "bob@example.com")
    for path in paths:
        assert client.get(path).status_code == 403
