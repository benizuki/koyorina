import asyncio
import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from backend.api import project_databases as api
from backend.core.auth import get_db
from backend.core.db import AppPublication, Project, User
from backend.core.project_databases import runtime_url
from backend.domain.preview_env import InvalidEnvironment, parse
from backend.tests.test_preview_controller import controller_settings, launch, FakeKube, BUNDLE, LaunchInput
from backend.tests.test_publication import sessions, FakeController, BUILD, SHA, source, TENANT, PROJECT
from backend.worker.preview_controller import Provisioner
from backend.worker.publication_controller import PublishInput
import pytest

URL = "postgresql+psycopg://app_reader:test@db.example.com:5432/quality_dev_abc?hostaddr=10.0.0.9&sslmode=verify-full&sslrootcert=system"


@pytest.mark.parametrize(("override", "expected"), [
    ({}, "10.0.0.9"), ({"host": ""}, "10.0.0.9"), ({"host": "DB.example.com"}, "db.example.com"),
])
def test_registration_certificate_identity_defaults_to_address(monkeypatch, override, expected):
    monkeypatch.setattr(api, "administrator", lambda *_: SimpleNamespace(id="admin"))
    monkeypatch.setattr(api, "encrypt", lambda *_: "encrypted")
    payload = api.InstanceInput(name="開発用", environment="preview", address="10.0.0.9",
                                admin_user="admin", password="example", **override)
    assert api.register(payload, Mock(), Mock())["host"] == expected


@pytest.mark.parametrize("prod_address", ["10.0.0.10", "postgresql.postgresql-test.svc"])
def test_separate_preparation_activation_and_environment(sessions, monkeypatch, prod_address):
    key = SecretStr("k" * 48)
    app = FastAPI()
    app.state.settings = SimpleNamespace(tenant_secret_key=key)
    from backend.api import publication
    app.state.sessions = sessions
    app.include_router(publication.router)
    app.include_router(api.router)
    def session():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = session
    with sessions.begin() as db:
        admin = User(email="admin@example.test", role="admin")
        db.add(admin); db.flush()
        uid = admin.id
        db.add(Project(id=PROJECT, tenant_id=TENANT, owner_id=uid, name="品質", audience="team", purpose="qa", fields=[]))
    monkeypatch.setattr("backend.api.masters.actor", lambda request, db: db.get(User, uid))
    monkeypatch.setattr("backend.api.publication.actor", lambda request, db: db.get(User, uid))
    monkeypatch.setattr(api, "actor", lambda request, db: db.get(User, uid))
    provision = Mock()
    monkeypatch.setattr(api, "provision", provision)
    client = TestClient(app)
    def register(env, ip, **options):
        return client.post("/api/system/postgres-instances", json={"name": env, "host": "",
            "address": ip, "admin_user": "provisioner", "password": "secret-password", "environment": env, **options})
    dev = register("preview", "10.0.0.9").json()
    prod = register("published", prod_address, tls_prefer=True).json()
    assert "password" not in str(dev)
    assert register("published", dev["address"]).status_code == 409
    path = f"/api/projects/{PROJECT}/databases/published"
    assert client.get(path).json()["instances"] == [{"id":prod["id"], "name":"published","database":None,"target_id":None}]
    assert client.put(path, json={"instance_id": dev["id"]}).status_code == 422
    missing = client.put(path, json={"instance_id": prod["id"], "slug": "legacy"})
    assert missing.status_code == 422 and "基本情報" in missing.json()["detail"]
    assert not provision.called
    with sessions.begin() as db:
        from backend.api.app_names import assign_name
        assign_name(db, db.get(Project, PROJECT), "quality")
    result = client.put(path, json={"instance_id": prod["id"]}).json()
    assert result["pending"] and result["active_id"] is None
    assert result["instances"][0]["database"] == "quality_prod_" + result["prepared_id"][:6]
    assert result["app_slug"] == "quality"
    name_path = f"/api/projects/{PROJECT}/app-name"
    assert client.get(name_path).json()["locked"] is True
    assert client.put(name_path, json={"slug": "quality"}).is_success
    assert client.put(name_path, json={"slug": "renamed"}).status_code == 409
    assert provision.call_count == 1
    assert provision.call_args.args[0].tls_prefer is True
    preview = path.replace("/published", "/preview")
    shared = client.put(preview, json={"instance_id": dev["id"]}).json()
    assert shared["instances"][0]["database"].startswith("quality_dev_")
    with sessions.begin() as db:
        db.add(AppPublication(project_id=PROJECT, status="running"))
    body = {"active_id":None, "prepared_id":result["prepared_id"]}
    assert client.post(path + "/apply", json=body).status_code == 409
    with sessions.begin() as db:
        assert runtime_url(db, PROJECT, "published", key.get_secret_value()) is None
        db.get(AppPublication, PROJECT).status = "stopped"
    assert client.post(path + "/apply", json=body).status_code == 200
    with sessions() as db:
        url = runtime_url(db, PROJECT, "published", key.get_secret_value())
        if prod_address.endswith(".svc"):
            assert f"@{prod_address}:5432/" in url and "hostaddr" not in url
        assert "sslmode=prefer" in url and "sslrootcert" not in url
        assert "provisioner" not in url and "secret-password" not in url
        assert result["instances"][0]["database"] in url
        assert runtime_url(db, PROJECT, "preview", key.get_secret_value()) is None
    assert client.put(path, json={"instance_id":None}).json()["active_id"] == result["prepared_id"]
    assert client.post(path + "/apply", json={"active_id":result["prepared_id"], "prepared_id":None}).json()["active_id"] is None
    with sessions.begin() as db:
        db.get(User, uid).role = "member"
    assert client.get("/api/system/postgres-instances").status_code == 403


@pytest.mark.parametrize(("tls_enabled", "tls_prefer", "ssl_options"), [
    (True, False, {"sslmode": "verify-full", "sslrootcert": "system"}),
    (True, True, {"sslmode": "prefer"}),
    (False, False, {"sslmode": "disable"}),
])
def test_transport_mode_for_provisioning_and_runtime(tls_enabled, tls_prefer, ssl_options):
    from backend.core.project_databases import connection_params
    from backend.domain.runtime_database import destination
    from sqlalchemy.engine import make_url
    params = connection_params("db.example.com", "10.0.0.9", 5432, "admin", "secret", tls_enabled, tls_prefer)
    options = {key: value for key, value in params.items() if key.startswith("ssl")}
    assert options == ssl_options
    query = {"hostaddr": params["hostaddr"], **options}
    url = make_url(URL).set(query=query)
    assert destination(url.render_as_string(hide_password=False)).cidr.with_prefixlen == "10.0.0.9/32"
    with pytest.raises(ValueError):
        destination(url.update_query_dict({"sslcert": "/tmp/client.pem"}).render_as_string(hide_password=False))


@pytest.mark.parametrize("url", [URL, URL.replace("sslmode=verify-full&sslrootcert=system", "sslmode=prefer")])
def test_runtime_uses_scoped_network_and_secrets(tmp_path, url):
    async def run():
        preview = Provisioner(controller_settings(tmp_path))
        fake = FakeKube(preview)
        kube = AsyncMock(wraps=fake.kube)
        preview.kube = kube
        payload = launch(BUNDLE["files"]).model_dump()
        payload["secret_env"] = {"DATABASE_URL": url}
        await preview.start(TENANT, PROJECT, LaunchInput.model_validate(payload))
        calls = [c for c in kube.await_args_list if c.args[:1] == ("PATCH",)]
        policy = next(c.kwargs["body"] for c in calls if c.kwargs.get("resource") == "networkpolicies")
        assert policy["spec"]["egress"] == [{"to":[{"ipBlock":{"cidr":"10.0.0.9/32"}}],
                                             "ports":[{"protocol":"TCP","port":5432}]}]
        deployment = next(c.args[3] for c in calls if c.args[1:2] == ("deployments",))
        env = deployment["spec"]["template"]["spec"]["containers"][0]["env"]
        db_vars = [e for e in env if e["name"] == "DATABASE_URL"]
        assert len(db_vars) == 1 and "secretKeyRef" in db_vars[0]["valueFrom"]
        assert url not in str(deployment)
        publication = FakeController()
        build = await publication.submit(BUILD, source())
        build.update(status="succeeded", digest=SHA)
        await publication.record("build-" + BUILD, build)
        await publication.publish(PROJECT, PublishInput(tenant_id=TENANT, build_id=BUILD,
            image=build["image"].rsplit(":",1)[0]+"@"+SHA, app_origin="https://app.example.com",
            forward_secret="s"*40, environment={"DATABASE_URL": url}))
        saved = publication.store[True,"networkpolicies","app-database-"+PROJECT]
        assert saved["spec"]["podSelector"]["matchLabels"] == {"koyorina-published":"published-"+PROJECT}
        secrets = [v for (runtime, kind, _),v in publication.store.items() if runtime and kind == "secrets"]
        assert any(base64.b64decode(v["data"].get("DATABASE_URL","")).decode() == url for v in secrets)
        await publication.stop(PROJECT)
        assert (True,"networkpolicies","app-database-"+PROJECT) not in publication.store
    asyncio.run(run())
    with pytest.raises(InvalidEnvironment):
        parse([{"name":"DATABASE_URL", "value":url}])


def test_connection_probe_uses_draft_or_saved_credentials(sessions, monkeypatch):
    app = FastAPI()
    app.state.settings = SimpleNamespace(tenant_secret_key=SecretStr("k" * 48))
    app.include_router(api.router)
    def session():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = session
    monkeypatch.setattr(api, "administrator", lambda *_: SimpleNamespace(id=None))
    probe = Mock()
    monkeypatch.setattr(api, "probe_connection", probe)
    client = TestClient(app)
    path = "/api/system/postgres-instances"
    draft = {"address": "10.0.0.9", "admin_user": "db_admin", "password": "sample-password"}
    assert client.post(path + "/test", json=draft).json() == {"ok": True}
    assert probe.call_args.args[0] == draft["address"]
    assert client.get(path).json() == []
    assert client.post(path + "/test", json={**draft, "address": "127.0.0.1"}).status_code == 422
    assert probe.call_count == 1
    row = client.post(path, json={**draft, "host": "db.example.com", "environment": "preview", "name": "QA"}).json()
    endpoint = path + "/" + row["id"] + "/test"
    for password in ("replacement", None):
        assert client.post(endpoint, json={"admin_user": "trial_user", "password": password}).status_code == 200
        probe.assert_called_with("db.example.com", draft["address"], 5432, "trial_user", password or draft["password"], True, False)
    assert client.get(path).json()[0]["admin_user"] == draft["admin_user"]
    assert row["tls_enabled"] is True
    assert client.post(endpoint, json={"admin_user": "db_admin", "tls_enabled": False}).status_code == 200
    probe.assert_called_with("db.example.com", draft["address"], 5432, "db_admin", draft["password"], False, False)
    assert client.get(path).json()[0]["tls_enabled"] is True
    changes = {"address": "10.0.1.8", "host": "", "port": 5433, "admin_user": "db_admin"}
    edit_path = path + "/" + row["id"]
    assert client.post(endpoint, json=changes).status_code == 422
    assert client.patch(edit_path, json={**changes, "name": "QA"}).status_code == 422
    changes["password"] = "updated-password"
    assert client.post(endpoint, json=changes).status_code == 200
    probe.assert_called_with("10.0.1.8", "10.0.1.8", 5433, "db_admin", "updated-password", True, False)
    assert client.get(path).json()[0]["host"] == "db.example.com"
    assert client.patch(edit_path, json={**changes, "name": "QA", "address": "127.0.0.1"}).status_code == 422
    saved = client.patch(edit_path, json={**changes, "name": "QA", "host": "updated.example.com"})
    assert saved.status_code == 200
    assert client.post(endpoint, json={"admin_user": "db_admin"}).status_code == 200
    probe.assert_called_with("updated.example.com", "10.0.1.8", 5433, "db_admin", "updated-password", True, False)
    prefer = {"name": "QA", "admin_user": "db_admin", "tls_prefer": True}
    assert client.post(endpoint, json=prefer).status_code == 200
    assert probe.call_args.args[-2:] == (True, True)
    assert client.get(path).json()[0]["tls_prefer"] is False
    assert client.patch(edit_path, json=prefer).json()["tls_prefer"] is True
    assert client.post(endpoint, json={"admin_user": "db_admin"}).status_code == 200
    assert probe.call_args.args[-2:] == (True, True)
    client.post(path, json={**draft, "environment": "published", "name": "Production"})
    assert client.patch(edit_path, json={**draft, "name": "QA", "port": 5432}).status_code == 409
    saved = client.patch(edit_path, json={"name": "QA", "admin_user": "db_admin", "tls_enabled": False})
    assert saved.json()["tls_enabled"] is False
    assert saved.json()["tls_prefer"] is False
    assert client.post(endpoint, json={"admin_user": "db_admin"}).status_code == 200
    assert probe.call_args.args[-2:] == (False, False)
    probe.side_effect = api.PostgresError("sensitive diagnostic")
    failure = client.post(endpoint, json={"admin_user": "db_admin"})
    assert failure.status_code == 502 and "sensitive diagnostic" not in failure.text


def test_service_database_connection_and_policy():
    from fastapi import HTTPException
    from backend.core.project_databases import connection_params
    from backend.domain.runtime_database import configure_network

    host = "postgresql.postgresql-dev.svc"
    params = connection_params(host, host, 5432, "admin", "password")
    assert params["host"] == host and "hostaddr" not in params
    url = f"postgresql+psycopg://app:test@{host}:5432/quality?sslmode=verify-full&sslrootcert=system"
    labels = {"project": PROJECT}
    service = {"spec": {"selector": {"app": "postgresql"}, "ports": [{"port": 5432, "targetPort": 5433}]}}
    kube = AsyncMock(side_effect=[service, {}])
    asyncio.run(configure_network(kube, PROJECT, labels, url))
    lookup, write = kube.await_args_list
    assert lookup.args == ("GET", "services", "postgresql") and lookup.kwargs == {"namespace": "postgresql-dev"}
    spec = write.kwargs["body"]["spec"]
    assert spec["podSelector"] == {"matchLabels": labels}
    assert spec["egress"] == [{"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "postgresql-dev"}},
                                      "podSelector": {"matchLabels": {"app": "postgresql"}}}],
                               "ports": [{"protocol": "TCP", "port": 5433}]}]
    for invalid in (None, {"spec": {"ports": [{"port": 5432}]}}, {"spec": {"selector": {"app": "postgresql"}}}):
        kube = AsyncMock(return_value=invalid)
        with pytest.raises(HTTPException):
            asyncio.run(configure_network(kube, PROJECT, labels, url))
        assert kube.await_count == 1


def test_short_database_name_retries_collision(sessions, monkeypatch):
    from uuid import UUID

    ids = iter(UUID(prefix + "-0000-4000-8000-000000000000")
               for prefix in ("abcd1200", "abcd1201", "ef345600"))
    monkeypatch.setattr(api, "uuid4", lambda: next(ids))
    with sessions.begin() as db:
        first = api.reserve_database(db, "one", "instance", "quality_dev", "encrypted")
        second = api.reserve_database(db, "two", "instance", "quality_dev", "encrypted")
        assert first.name == "quality_dev_abcd12"
        assert second.name == "quality_dev_ef3456"
        assert len(first.id) == len(second.id) == 36
