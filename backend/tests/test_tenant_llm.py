"""テナントの生成AI。テナントの値がシステムの既定より優先し、無ければ既定、使わせない指定もできる。"""
import asyncio
import json
from uuid import UUID

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from backend.core.db import Audit, TenantLlmSetting
from backend.domain import system_gemini, system_llm, tenant_llm
from backend.tests.test_api import context, login  # noqa: F401
from backend.tests.test_system_gemini import VERTEX, controller_settings
from backend.tests.test_system_llm import COMPATIBLE
from backend.tests.test_tenant_admins import two_tenants
from backend.tests.test_tenant_ai import KEY

TENANT = str(UUID(int=7))
TENANT_VERTEX = {**VERTEX, "gcp_project": "tenant-project-01", "wif_project_number": "123456789012",
                 "wif_pool_id": "tenant-pool", "wif_provider_id": "tenant-provider"}


def with_controller(client, monkeypatch):
    client.app.state.settings = client.app.state.settings.model_copy(
        update={"codex_controller_url": "http://127.0.0.1:8091", "tenant_secret_key": SecretStr(KEY)})
    sent = []

    async def controller_system(settings, method, path, body=None, timeout=420):
        sent.append((path, body))
        return {}
    monkeypatch.setattr("backend.api.tenant_llm.controller_system", controller_system)
    return sent


def test_tenant_values_are_saved_sent_and_never_returned(context, monkeypatch):
    client, sessions = context
    first, _, _ = two_tenants(sessions)
    sent = with_controller(client, monkeypatch)
    login(client)
    response = client.put(f"/api/tenants/{first}/llm/openai_compatible",
                          json={"mode": "tenant", "settings": COMPATIBLE})
    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "tenant" and "sk-compatible" not in response.text
    path, body = sent[-1]
    assert path == f"/settings/tenants/{first}/llm"
    assert body["openai_compatible"]["api_key"] == "sk-compatible-only"
    # 使わせない指定と、既定に戻す指定。
    client.put(f"/api/tenants/{first}/llm/gemini", json={"mode": "disabled"})
    assert sent[-1][1]["disabled"] == ["gemini"]
    listed = client.get(f"/api/tenants/{first}/llm").json()
    assert listed["gemini"]["mode"] == "disabled" and listed["antigravity"]["mode"] == "system"
    client.put(f"/api/tenants/{first}/llm/gemini", json={"mode": "system"})
    assert client.get(f"/api/tenants/{first}/llm").json()["gemini"]["mode"] == "system"
    with sessions() as db:
        value = db.get(TenantLlmSetting, (first, "openai_compatible")).value
        assert "sk-compatible" not in json.dumps(value)
        details = [a.detail for a in db.scalars(select(Audit).where(Audit.action == "tenant.llm_updated"))]
        assert all("sk-" not in (d or "") for d in details)


def test_only_that_tenants_admins_change_it(context, monkeypatch):
    client, sessions = context
    first, second, bob = two_tenants(sessions)
    with_controller(client, monkeypatch)
    login(client)
    client.patch(f"/api/users/{bob}", json={"email": "bob@example.com", "role": "member",
                                            "tenants": [{"tenant_id": first, "role": "admin"},
                                                        {"tenant_id": second, "role": "developer"}]})
    login(client, "bob@example.com")
    assert client.put(f"/api/tenants/{first}/llm/gemini", json={"mode": "disabled"}).status_code == 200
    assert client.put(f"/api/tenants/{second}/llm/gemini", json={"mode": "disabled"}).status_code == 403
    assert client.get(f"/api/tenants/{second}/llm").status_code == 403


def test_model_choices_follow_the_tenant(context, monkeypatch):
    client, sessions = context
    first, second, _ = two_tenants(sessions)
    with_controller(client, monkeypatch)
    login(client)
    client.put(f"/api/tenants/{first}/llm/openai_compatible", json={"mode": "tenant", "settings": COMPATIBLE})
    providers = {o["provider"] for o in client.get(f"/api/codex/models?tenant_id={first}").json()["models"]}
    assert "openai_compatible" in providers
    others = {o["provider"] for o in client.get(f"/api/codex/models?tenant_id={second}").json()["models"]}
    assert "openai_compatible" not in others


def run_effective(system=None, tenant=None):
    from backend.worker.controller import Provisioner
    provisioner = Provisioner(controller_settings())

    async def kube(method, resource, name="", body=None, query="", text=False):
        if resource != "configmaps":
            return None
        if "-tenant-llm-" in name:
            return {"data": tenant} if tenant else None
        return {"data": system} if system and name.endswith("system-gemini") else None
    provisioner.kube = kube
    return asyncio.run(provisioner.effective(TENANT))


def controller_data(payload_rows):
    """main app の送る形を、controller が ConfigMap に書く形にする（set_tenant_llm と同じ規則）。"""
    from backend.worker.controller import Provisioner, TenantLlmInput
    written = {}
    provisioner = Provisioner(controller_settings())

    async def kube(method, resource, name="", body=None, query="", text=False):
        if method == "POST":
            written[(resource, body["metadata"]["name"])] = body
    provisioner.kube = kube
    provisioner.retire_stale_soon = lambda: None
    asyncio.run(provisioner.set_tenant_llm(TENANT, TenantLlmInput(**tenant_llm.controller_payload(payload_rows, KEY))))
    return written


def test_tenant_vertex_uses_its_own_identity_and_project():
    from backend.worker.controller import agent_service_account, resources
    rows = {"gemini": system_gemini.apply(None, system_gemini.SystemGeminiInput(**TENANT_VERTEX), KEY)}
    written = controller_data(rows)
    config = next(body for (kind, _), body in written.items() if kind == "configmaps")
    settings, wif = run_effective(tenant=config["data"])
    assert settings.vertex_project == "tenant-project-01"
    assert "tenant-pool" in wif["audience"]
    pod = resources(UUID(int=1), settings, "shared", tenant=TENANT, wif=wif)["pods"]["spec"]
    assert pod["serviceAccountName"] == agent_service_account(settings)
    assert "-agent-t-" in pod["serviceAccountName"]
    vertex = next(v for v in pod["volumes"] if v["name"] == "vertex")
    assert vertex["projected"]["sources"][1]["configMap"]["name"] == config["metadata"]["name"]


def test_disabling_gemini_for_a_tenant_hides_the_system_default():
    from backend.worker.controller import worker_route
    from fastapi import HTTPException
    settings, wif = run_effective(system={"backend": "developer", "model": "m"}, tenant={"gemini.disabled": "true"})
    assert wif is None
    with pytest.raises(HTTPException):
        worker_route(settings, "gemini")


def test_without_tenant_values_the_system_default_is_used():
    settings, _ = run_effective(system={"backend": "developer", "model": "system-model"})
    assert settings.gemini_api_backend == "developer" and settings.gemini_model == "system-model"


def test_tenant_keys_go_to_their_own_secrets():
    rows = {"openai_compatible": system_llm.apply(None, system_llm.OpenAICompatibleInput(**COMPATIBLE), KEY,
                                                  key_required=True)}
    written = controller_data(rows)
    secrets = {name: body for (kind, name), body in written.items() if kind == "secrets"}
    assert len(secrets) == 1 and next(iter(secrets)).endswith("-openai-compatible")
    config = next(body for (kind, _), body in written.items() if kind == "configmaps")
    assert "sk-compatible" not in json.dumps(config)


def test_tenant_default_routes_generation_and_specification(context, monkeypatch):
    from backend.tests.test_projects import INPUT
    from backend.tests.test_purpose_draft import payload
    client, sessions = context
    first, second, _ = two_tenants(sessions)
    with_controller(client, monkeypatch)
    login(client)
    path = f"/api/tenants/{first}/llm"
    key = "sk-" + "example" * 4
    saved = client.put(path + "/codex", json={"mode": "tenant", "settings": {"enabled": True, "api_key": key}})
    assert saved.status_code == 200 and key not in saved.text
    assert client.put(path + "/default", json={"provider": "codex"}).status_code == 200
    assert client.get(path).json()["default_provider"] == "codex"
    assert client.get(f"/api/tenants/{second}/llm").json()["default_provider"] is None
    calls = []

    async def relay(settings, user_id, method, endpoint, body=None, *, tenant_id, **kwargs):
        assert str(tenant_id) == first
        calls.append(endpoint)
        if endpoint == "/account":
            return {"status": "connected"}
        if endpoint.startswith("/purpose-draft"):
            return {"purpose": "品質を記録して確認します。"}
        if endpoint == "/jobs/start":
            assert body["generator"] == "codex"
            return {"status": "starting"}
        return {"status": "idle"}

    monkeypatch.setattr("backend.api.generation.controller", relay)
    monkeypatch.setattr("backend.api.projects.controller", relay)
    project = client.post("/api/projects", params={"tenant_id": first}, json=INPUT | {"app_slug": "test-app"}).json()
    assert project["default_provider"] == "codex"
    base = "/api/projects/" + project["id"]
    assert client.post("/api/projects/purpose-draft", params={"tenant_id": first}, json=payload()).status_code == 200
    assert client.post(base + "/interview", json={}).status_code == 202
    assert client.post(base + "/approve", json={"revision": 1}).status_code == 200
    assert client.post(base + "/generate", json={"provider": "gemini"}).status_code == 409
    assert client.post(base + "/generate", json={}).status_code == 202
    assert calls == ["/purpose-draft?provider=codex", f"/projects/{project['id']}/interview?provider=codex",
                     "/account", f"/projects/{project['id']}/attachments", "/jobs/start"]
    client.put(path + "/codex", json={"mode": "disabled"})
    assert client.post(base + "/interview", json={}).status_code == 403
    assert client.put(path + "/default", json={"provider": None}).status_code == 200


def test_codex_secret_is_tenant_specific_and_rotation_changes_worker_fingerprint():
    from backend.worker.controller import llm_fingerprint, worker_route
    from fastapi import HTTPException
    key = "sk-" + "sample" * 4
    value = tenant_llm.apply("codex", None, tenant_llm.parse("codex", {"enabled": True, "api_key": key}), KEY)
    def effective():
        objects = controller_data({"codex": value})
        config = next(body["data"] for (kind, _), body in objects.items() if kind == "configmaps")
        secret = next(body for (kind, _), body in objects.items() if kind == "secrets")
        settings, wif = run_effective(tenant=config)
        assert secret["metadata"]["name"] == settings.codex_api_key_secret
        assert secret["stringData"]["OPENAI_API_KEY"] == key
        return llm_fingerprint(settings, wif)
    assert effective() != effective()
    settings, _ = run_effective(tenant={"codex.enabled": "false", "codex.disabled": "true"})
    with pytest.raises(HTTPException):
        worker_route(settings, "codex")


def test_gemini_only_features_use_the_authorized_tenant_worker(context, monkeypatch):
    from backend.tests.test_pdf_fields import HEADERS, PDF
    from backend.tests.test_voice import WAV
    client, sessions = context
    first, _, _ = two_tenants(sessions)
    with_controller(client, monkeypatch)
    login(client)
    client.app.state.settings.pdf_extraction_enabled = True
    path = f"/api/tenants/{first}/llm"
    assert client.put(path + "/gemini", json={"mode": "tenant", "settings": TENANT_VERTEX}).status_code == 200
    assert client.put(path + "/default", json={"provider": "claude"}).status_code == 200
    calls = []

    async def relay(settings, user_id, method, endpoint, body, *, tenant_id, timeout):
        assert tenant_id == first
        calls.append(endpoint)
        if endpoint.endswith("/voice"):
            return {"text": "入力の確認"}
        return {"fields": [{"name": "数量", "kind": "number", "required": False}]}

    monkeypatch.setattr("backend.core.generation_client.controller", relay)
    query = {"tenant_id": first}
    assert client.post("/api/pdf-fields", params=query, content=PDF, headers=HEADERS).status_code == 200
    assert client.post("/api/voice", params=query, content=WAV, headers={"Content-Type": "audio/wav"}).status_code == 200
    client.put(path + "/gemini", json={"mode": "disabled"})
    assert client.post("/api/pdf-fields", params=query, content=PDF, headers=HEADERS).status_code == 403
    assert calls == ["/gemini-media/pdf", "/gemini-media/voice"]
