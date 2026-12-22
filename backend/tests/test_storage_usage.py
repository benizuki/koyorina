from fastapi.testclient import TestClient

from backend.config.settings import Settings
from backend.core.db import Base, StorageUsageSnapshot, Tenant, User
from backend.main import create_app


def test_platform_admin_refreshes_and_reads_tenant_storage(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, app_env="production",
        database_url="postgresql+psycopg://test:test@localhost/test", app_origin="https://forge.test",
        app_session_secret="test-only-session-secret-at-least-32-characters",
        google_oauth_client_id="test-client")
    settings = settings.model_copy(update={"database_url": f"sqlite:///{tmp_path / 'storage.db'}"})
    app = create_app(settings)
    Base.metadata.create_all(app.state.sessions.kw["bind"])
    with app.state.sessions.begin() as db:
        admin, tenant = User(email="admin@example.com", role="admin"), Tenant(name="営業")
        db.add_all([admin, tenant]); db.flush(); tenant_id = tenant.id

    monkeypatch.setattr("backend.main.id_token.verify_oauth2_token", lambda *args, **kwargs:
        {"email": "admin@example.com", "email_verified": True, "iss": "https://accounts.google.com"})

    async def measured(_settings, _tenant):
        return [
            {"kind": "generation", "claim_name": "generation", "storage_class": "local-path", "status": "ok",
             "requested_bytes": 1000, "used_bytes": 850, "capacity_bytes": 10000,
             "available_bytes": 1500, "measured_at": "2026-09-20T00:00:00+00:00"},
            {"kind": "preview", "claim_name": "preview", "status": "missing",
             "requested_bytes": 1000, "used_bytes": 0, "capacity_bytes": 0,
             "available_bytes": 0, "measured_at": "2026-09-20T00:00:00+00:00"}]
    monkeypatch.setattr("backend.api.storage_usage.measure_pair", measured)

    with TestClient(app, base_url="https://forge.test", headers={"Origin": "https://forge.test"}) as client:
        assert client.post("/auth/google", json={"credential": "admin@example.com"}).status_code == 200
        refreshed = client.post("/api/admin/storage-usage", json={})
        assert refreshed.status_code == 200
        row = refreshed.json()["tenants"][0]
        assert row["tenant_id"] == tenant_id and row["generation"]["level"] == "warning"
        assert refreshed.json()["node"]["level"] == "warning"
        cached = client.get("/api/admin/storage-usage").json()
        assert cached["totals"]["used_bytes"] == 850

        path = f"/api/admin/storage-usage/{tenant_id}"
        change = {"size_gib": 40, "current_bytes": 1000, "storage_class": "local-path"}
        assert client.put(path + "/preview", json=change).status_code == 409
        assert client.put(path + "/generation", json=change).status_code == 200
        assert client.put(path + "/generation", json=change).status_code == 409
        refreshed = client.post("/api/admin/storage-usage", json={}).json()["tenants"][0]
        assert refreshed["generation"]["basis_bytes"] == 40 * 1024**3
        assert refreshed["generation"]["requested_bytes"] == 1000
        assert refreshed["generation"]["level"] == "ok"
        assert refreshed["preview"]["basis_bytes"] == 1000
        change.update(size_gib=30, current_bytes=40 * 1024**3)
        assert client.put(path + "/generation", json=change).status_code == 422

        # どのStorageClassを拡張不可とみなすかは設定で決まる。
        assert refreshed["generation"]["fixed_size"] and not refreshed["preview"]["fixed_size"]
        app.state.settings = settings.model_copy(update={"fixed_storage_classes": "other, standard"})
        moved = client.get("/api/admin/storage-usage").json()["tenants"][0]["generation"]
        assert not moved["fixed_size"] and moved["basis_bytes"] == 1000
        app.state.settings = settings

        with app.state.sessions.begin() as db:
            preview = db.get(StorageUsageSnapshot, (tenant_id, "preview"))
            preview.status, preview.storage_class = "ok", "standard"
        async def expand(_settings, tenant, kind, payload):
            assert str(tenant) == tenant_id and kind == "preview" and payload.size_gib == 30
        monkeypatch.setattr("backend.api.storage_usage.request_expansion", expand)
        change.update(current_bytes=1000, storage_class="standard")
        result = client.put(path + "/preview", json=change)
        assert result.json()["tenants"][0]["preview"]["requested_bytes"] == 30 * 1024**3

    with app.state.sessions() as db:
        assert db.get(StorageUsageSnapshot, (tenant_id, "generation")).used_bytes == 850


def test_controllers_only_expand_current_tenant_claim(tmp_path):
    from uuid import uuid4
    from backend.domain.tenant_storage import generation_claim, preview_claim
    from backend.tests.test_preview_controller import controller_settings
    from backend.tests.test_worker_separation import config
    from backend.worker import controller, preview_controller

    tenant = uuid4()
    for module, settings, claim in [(controller, config(), generation_claim(tenant)),
                                    (preview_controller, controller_settings(tmp_path), preview_claim(tenant))]:
        app = module.create_controller(settings)
        updates = []

        async def kube(method, resource, name, body=None):
            assert resource == "persistentvolumeclaims" and name == claim
            if method == "GET":
                return {"metadata": {"resourceVersion": "42"}, "spec": {"storageClassName": "standard",
                        "resources": {"requests": {"storage": "20Gi"}}}}
            assert method == "PATCH"
            updates.append(body)
            return body

        app.state.provisioner.kube = kube
        url = f"/tenants/{tenant}/storage"
        with TestClient(app, headers={"Authorization": "Bearer " + settings.token.get_secret_value()}) as client:
            change = {"size_gib": 30, "current_bytes": 20 * 1024**3, "storage_class": "standard"}
            assert client.put(url, json={**change, "size_gib": 10}).status_code == 409
            assert client.put(url, json={**change, "current_bytes": 1}).status_code == 409
            assert client.put(url, json=change).json() == {"requested_bytes": 30 * 1024**3}
            assert updates == [{"metadata": {"resourceVersion": "42"},
                                "spec": {"resources": {"requests": {"storage": "30Gi"}}}}]

        fixed = module.create_controller(settings.model_copy(update={"fixed_storage_classes": "other, standard"}))
        fixed.state.provisioner.kube = kube
        with TestClient(fixed, headers={"Authorization": "Bearer " + settings.token.get_secret_value()}) as client:
            assert client.put(url, json=change).status_code == 409
            assert len(updates) == 1
