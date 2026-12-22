"""Codexのモデル一覧。Podが止まっていても、前回取れた一覧から選べる。"""
import asyncio
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.core import codex_models
from backend.core.db import Base, SystemSetting, TenantLlmSetting, User
from backend.tests.test_admin_project_view import context, login  # noqa: F401

MODEL = {"id": "gpt-6.1-sol", "label": "GPT-6.1-Sol", "provider": "codex", "description": "",
         "efforts": ["low"], "default_effort": "low", "is_default": True}
PREPARING = {"models": [], "status": "preparing"}
TENANT = "00000000-0000-4000-8000-0000000000aa"


@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return sessionmaker(engine)


def ask(sessions, reply, user="u1", tenant=None):
    async def request():
        if isinstance(reply, Exception):
            raise reply
        return reply
    return asyncio.run(codex_models.listing(sessions, user, tenant, request()))


def put(sessions, row):
    with sessions() as db:
        db.merge(row)
        db.commit()


def shared(sealed, enabled=True):
    return {"enabled": enabled, "api_key_encrypted": sealed}


def test_the_last_list_is_offered_while_the_pod_starts(sessions):
    assert ask(sessions, PREPARING) == {"models": [], "status": "preparing", "cached": False}
    assert ask(sessions, {"models": [MODEL]}) == {"models": [MODEL], "status": "ready", "cached": False}
    # 画面が取り直せるように、準備中であることは伝え続ける。
    assert ask(sessions, PREPARING) == {"models": [MODEL], "status": "preparing", "cached": True}
    assert ask(sessions, HTTPException(503, "down")) == {"models": [MODEL], "status": "unavailable", "cached": True}
    newer = {**MODEL, "id": "gpt-6.3-astra"}
    ask(sessions, {"models": [newer]})
    assert ask(sessions, PREPARING)["models"] == [newer]


def test_an_old_list_is_not_offered_without_a_connection(sessions):
    ask(sessions, {"models": [MODEL]})
    assert ask(sessions, {"models": [], "status": "disconnected"})["models"] == []
    with pytest.raises(HTTPException) as error:
        ask(sessions, HTTPException(409, "使えません"))
    assert error.value.status_code == 409
    assert ask(sessions, PREPARING, user="u2")["models"] == []  # 他の人の一覧は出さない。
    with sessions() as db:
        codex_models.forget_individual(db, "u1")
        db.commit()
    assert ask(sessions, PREPARING)["models"] == []


def test_shared_key_lists_follow_the_key(sessions):
    put(sessions, SystemSetting(key="codex", value=shared("sealed-1")))
    ask(sessions, {"models": [MODEL]})
    # 同じキーを使う人とテナントには同じ一覧が出る。
    assert ask(sessions, PREPARING, user="u2", tenant=TENANT)["models"] == [MODEL]
    put(sessions, SystemSetting(key="codex", value=shared("sealed-2")))
    assert ask(sessions, PREPARING)["models"] == []
    ask(sessions, {"models": [MODEL]})
    # テナントが別のキーを使う、または各自の接続を使うなら、システムの一覧は使わない。
    put(sessions, TenantLlmSetting(tenant_id=TENANT, kind="codex", value=shared("sealed-3")))
    assert ask(sessions, PREPARING, tenant=TENANT)["models"] == []
    put(sessions, TenantLlmSetting(tenant_id=TENANT, kind="codex", value=shared("sealed-3", enabled=False)))
    assert ask(sessions, PREPARING, tenant=TENANT)["models"] == []
    with sessions() as db:
        assert "sealed" not in str([row.value for row in db.query(SystemSetting)
                                    if row.key.startswith(codex_models.PREFIX)])


def test_roles_can_be_saved_while_the_pod_is_stopped(context, monkeypatch):  # noqa: F811
    client, _ = context
    login(client, "admin@example.com")
    client.app.state.settings = client.app.state.settings.model_copy(update={
        "codex_enabled": True, "codex_controller_url": "http://127.0.0.1:8091"})
    other = {**MODEL, "id": "gpt-6.2-sol", "is_default": False}
    replies = {"value": {"models": [MODEL, other]}}

    async def call(settings, user_id, method, path, body=None, **kwargs):
        return replies["value"]
    monkeypatch.setattr("backend.api.codex.controller", call)
    url = "/api/system/generation-roles"
    body = {"roles": {"coder": {"provider": "codex", "model": MODEL["id"]},
                      "reviewer": {"provider": "codex", "model": other["id"]}}}
    replies["value"] = PREPARING
    assert client.put(url, json=body).status_code == 422
    replies["value"] = {"models": [MODEL, other]}
    client.get("/api/codex/models")
    replies["value"] = PREPARING
    listing = client.get("/api/codex/models").json()
    assert listing["codex_status"] == "preparing" and listing["codex_cached"]
    assert {MODEL["id"], other["id"]} <= {item["id"] for item in listing["models"]}
    assert client.put(url, json=body).status_code == 200
    # 接続を解除したら、覚えていた一覧も消える。
    replies["value"] = {"status": "disconnected"}
    assert client.post("/api/codex/logout", json={}).status_code == 200
    replies["value"] = PREPARING
    assert not client.get("/api/codex/models").json()["codex_cached"]


def test_the_screen_is_told_when_the_user_may_not_use_codex(context):  # noqa: F811
    """黙って外すと、取得の失敗と区別できない。"""
    client, _ = context
    login(client, "admin@example.com")
    client.app.state.settings = client.app.state.settings.model_copy(update={
        "codex_enabled": True, "codex_controller_url": "http://127.0.0.1:8091"})
    with client.app.state.sessions() as db:
        for user in db.query(User):
            user.codex_enabled = False
        db.commit()
    assert client.get("/api/codex/models").json()["codex_status"] == "disabled"
    client.app.state.settings = client.app.state.settings.model_copy(update={"codex_enabled": False})
    assert client.get("/api/codex/models").json()["codex_status"] is None
