"""Googleドライブの選択（Picker）・選択記録・委任トークン・アプリ向け内部API。"""
from datetime import timedelta
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select

from backend.core import drive_selections
from backend.core.db import Audit, GoogleDriveSelection, Project, User, now
from backend.domain import drive_delegation, google_drive, google_oauth, preview_env
from backend.domain.preview import forward_secret, request_headers
from backend.domain.publication import published_secret
from backend.tests.test_api import context, login  # noqa: F401
from backend.tests.test_google_drive_settings import VALUES
from backend.tests.test_google_oauth import FakeGoogle, begin, consented, ready  # noqa: F401
from backend.tests.test_tenant_ai import KEY

SECRET = "test-only-session-key-32-characters-long"
USER, PROJECT = str(uuid4()), str(uuid4())


# ---- 委任トークン（DB不要）--------------------------------------------------------------

def test_grant_roundtrip_and_tampering():
    token = drive_delegation.sign_grant(SECRET, USER, PROJECT, "preview")
    assert drive_delegation.read_grant(SECRET, token) == {"u": USER, "p": PROJECT, "k": "preview"}
    assert drive_delegation.read_grant("another-secret-" + "x" * 20, token) is None
    # 末尾のBase64の文字は使わないビットを含み、書き換えても同じ値に戻ることがある。本文の途中を変える。
    flipped = token[:5] + ("A" if token[5] != "A" else "B") + token[6:]
    assert drive_delegation.read_grant(SECRET, flipped) is None
    assert drive_delegation.read_grant(SECRET, "") is None and drive_delegation.read_grant(SECRET, "x" * 3000) is None
    with pytest.raises(ValueError):
        drive_delegation.sign_grant(SECRET, USER, PROJECT, "other")


def test_grant_expires_and_purposes_are_not_interchangeable():
    token = drive_delegation.sign_grant(SECRET, USER, PROJECT, "published")
    assert drive_delegation._read(SECRET, "grant", token, -1) is None  # 期限切れ
    # grant を picker として、picker を grant として使えない。
    assert drive_delegation.read_picker(SECRET, token) is None
    picker = drive_delegation.sign_picker(SECRET, USER, PROJECT, "preview", "https://a.forge.test")
    assert drive_delegation.read_grant(SECRET, picker) is None
    assert drive_delegation.read_picker(SECRET, picker)["o"] == "https://a.forge.test"


@pytest.mark.parametrize("origin", ["javascript:alert(1)", "https://a.test/path", "https://a.test\nx", ""])
def test_a_picker_token_with_a_malformed_origin_is_rejected(origin):
    assert drive_delegation.read_picker(SECRET, drive_delegation.sign_picker(SECRET, USER, PROJECT, "preview", origin)) is None


def test_the_header_is_added_by_koyorina_and_cannot_be_forged_by_a_client():
    assert drive_delegation.grant_headers("", USER, PROJECT, "preview") == {}
    forwarded = request_headers([("X-Forge-Drive-Grant", "forged"), ("x-forge-auth", "forged"), ("accept", "*/*")],
                                PROJECT, "session")
    assert "X-Forge-Drive-Grant" not in forwarded and "x-forge-auth" not in forwarded and forwarded["accept"] == "*/*"


def test_the_internal_url_reaches_only_apps_of_enabled_tenants_and_cannot_be_overridden():
    from backend.tests.test_google_drive_settings import TENANT_OFF, TENANT_ON
    value = google_drive.apply(None, google_drive.SystemGoogleDriveInput(**VALUES), KEY)
    assert google_drive.environment(value, TENANT_ON, "http://koyorina.koyorina.svc:8080/") == {
        "KOYORINA_INTERNAL_URL": "http://koyorina.koyorina.svc:8080"}
    assert google_drive.environment(value, TENANT_OFF, "http://x") == {}
    assert google_drive.environment(None, TENANT_ON, "http://x") == {}
    assert google_drive.environment(value, TENANT_ON, "") == {}
    from backend.domain.preview import PLATFORM_ADDED
    assert google_drive.INTERNAL_URL in PLATFORM_ADDED and google_drive.INTERNAL_URL in preview_env.RESERVED


# ---- 内部API・Picker（実DB）----------------------------------------------------------------

def make_project(sessions, tenant, owner="alice@example.com"):
    with sessions() as db:
        user = db.scalar(select(User).where(User.email == owner))
        project = Project(owner_id=user.id, tenant_id=tenant, name="取込", purpose="Driveを読む",
                          audience="team", fields=[])
        db.add(project)
        db.commit()
        return project.id, user.id


def delegation(project, user, kind="preview", secret=None):
    secret = secret or (forward_secret(project, SECRET) if kind == "preview" else published_secret(project, SECRET))
    return {"X-Forge-Drive-Grant": drive_delegation.sign_grant(SECRET, user, project, kind), "X-Forge-Auth": secret}


def picker_token(client, project, user):
    response = client.post("/internal/google/picker-sessions", headers=delegation(project, user))
    assert response.status_code == 200, response.text
    return response.json()["picker_url"].split("token=")[1]


FILES = {"fileAAAAAAAAAA": ("売上.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
         "folderBBBBBBBB": ("請求書フォルダ", google_drive.__dict__.get("FOLDER", "application/vnd.google-apps.folder"))}


@pytest.fixture
def picked(ready, monkeypatch):
    client, sessions, tenant, google = ready
    project, user = make_project(sessions, tenant)
    consented(client, tenant)

    def drive_get(url, token, params):
        file_id = url.rsplit("/", 1)[-1]
        if file_id in FILES:
            name, mime = FILES[file_id]
            return httpx.Response(200, json={"id": file_id, "name": name, "mimeType": mime})
        return httpx.Response(404, json={})
    monkeypatch.setattr(google_oauth, "_get", drive_get)
    return client, sessions, tenant, project, user


def test_the_internal_api_needs_both_the_delegation_and_the_projects_secret(ready):
    client, sessions, tenant, _ = ready
    project, user = make_project(sessions, tenant)
    url = "/internal/google/selections"
    assert client.get(url).status_code == 401
    assert client.get(url, headers={**delegation(project, user), "X-Forge-Auth": "wrong"}).status_code == 401
    assert client.get(url, headers={"X-Forge-Drive-Grant": delegation(project, user)["X-Forge-Drive-Grant"]}
                      ).status_code == 401
    # 公開版の委任に、プレビューの合言葉は使えない（逆も同じ）。
    assert client.get(url, headers=delegation(project, user, "published", forward_secret(project, SECRET))
                      ).status_code == 401
    other, _ = make_project(sessions, tenant)
    assert client.get(url, headers={**delegation(project, user), "X-Forge-Auth": forward_secret(other, SECRET)}
                      ).status_code == 401
    assert client.get(url, headers=delegation(project, user)).status_code == 200


def test_a_tenant_without_the_feature_is_refused(ready):
    client, sessions, _, _ = ready
    project, user = make_project(sessions, client.second_tenant)
    assert client.post("/internal/google/picker-sessions", headers=delegation(project, user)).status_code == 409


def test_the_picker_url_is_bound_to_the_app_origin(ready):
    client, sessions, tenant, _ = ready
    project, user = make_project(sessions, tenant)
    token = picker_token(client, project, user)
    data = drive_delegation.read_picker(SECRET, token)
    assert data["o"] == f"https://{project}-dev.forge.test" and data["u"] == user and data["p"] == project


def test_the_picker_page_sends_a_user_without_consent_to_consent_and_then_serves_the_page(ready):
    client, sessions, tenant, _ = ready
    project, user = make_project(sessions, tenant)
    token = picker_token(client, project, user)
    first = client.get("/api/google/picker", params={"token": token}, follow_redirects=False)
    assert first.status_code == 303 and first.headers["location"].startswith("/api/google/oauth/start")
    consented(client, tenant)
    page = client.get("/api/google/picker", params={"token": token})
    assert page.status_code == 200 and "/api/google/picker.js" in page.text
    assert "https://apis.google.com" in page.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert "'unsafe-inline'" not in page.headers["content-security-policy"].split("script-src")[1].split(";")[0]


def test_the_picker_rejects_other_users_and_bad_links(ready):
    client, sessions, tenant, _ = ready
    project, user = make_project(sessions, tenant)
    token = picker_token(client, project, user)
    assert client.get("/api/google/picker", params={"token": "forged"}).status_code == 400
    assert client.get("/api/google/picker/context", params={"token": "forged"}).status_code == 400
    login(client, "bob@example.com")  # 別の利用者がリンクを開いた
    assert client.get("/api/google/picker", params={"token": token}).status_code == 403
    assert client.get("/api/google/picker/context", params={"token": token}).status_code == 403


def test_the_context_gives_the_picker_what_it_needs_and_the_origin_to_answer(picked):
    client, _, _, project, user = picked
    token = picker_token(client, project, user)
    body = client.get("/api/google/picker/context", params={"token": token}).json()
    assert body["access_token"] == "ya29.access" and body["api_key"] == VALUES["picker_api_key"]
    assert body["app_id"] == VALUES["project_number"] and body["origin"] == f"https://{project}-dev.forge.test"
    assert "client_secret" not in str(body) and "1//refresh" not in str(body)


def test_selections_are_verified_with_google_stored_and_listed_without_drive_ids(picked):
    client, sessions, _, project, user = picked
    token = picker_token(client, project, user)
    response = client.post("/api/google/picker/selections",
                           json={"token": token, "ids": ["fileAAAAAAAAAA", "folderBBBBBBBB", "fileAAAAAAAAAA"]})
    assert response.status_code == 200, response.text
    names = {item["name"]: item for item in response.json()["selections"]}
    assert names["請求書フォルダ"]["is_folder"] is True and names["売上.xlsx"]["is_folder"] is False
    assert len(response.json()["selections"]) == 2  # 重複は1つに
    assert "fileAAAAAAAAAA" not in response.text and "folderBBBBBBBB" not in response.text
    listed = client.get("/internal/google/selections", headers=delegation(project, user)).json()["selections"]
    assert {item["name"] for item in listed} == set(names)
    with sessions() as db:
        audit = " ".join(f"{a.action} {a.detail}" for a in db.scalars(select(Audit)))
        assert "売上" not in audit and "fileAAAAAAAAAA" not in audit and "google_drive.selected" in audit


def test_unknown_or_malformed_ids_are_refused_and_nothing_is_stored(picked):
    client, sessions, _, project, user = picked
    token = picker_token(client, project, user)
    assert client.post("/api/google/picker/selections",
                       json={"token": token, "ids": ["fileAAAAAAAAAA", "missingXXXXXXX"]}).status_code == 422
    assert client.post("/api/google/picker/selections",
                       json={"token": token, "ids": ["../etc/passwd"]}).status_code == 422
    assert client.post("/api/google/picker/selections", json={"token": token, "ids": []}).status_code == 422
    with sessions() as db:
        assert db.scalar(select(GoogleDriveSelection)) is None


def select_one(client, project, user, ids=("fileAAAAAAAAAA",)):
    token = picker_token(client, project, user)
    return client.post("/api/google/picker/selections", json={"token": token, "ids": list(ids)}).json()["selections"]


def test_an_app_sees_only_its_own_selections(picked):
    client, sessions, tenant, project, user = picked
    other, _ = make_project(sessions, tenant)
    select_one(client, project, user)
    assert client.get("/internal/google/selections", headers=delegation(other, user)).json()["selections"] == []
    # 公開版からは、プレビューで選んだものは見えない。
    assert client.get("/internal/google/selections",
                      headers=delegation(project, user, "published")).json()["selections"] == []


def test_selections_can_be_deleted_only_by_their_own_app_and_expire(picked):
    client, sessions, tenant, project, user = picked
    other, _ = make_project(sessions, tenant)
    chosen = select_one(client, project, user)[0]["id"]
    assert client.delete(f"/internal/google/selections/{chosen}", headers=delegation(other, user)).status_code == 404
    assert client.delete(f"/internal/google/selections/{chosen}", headers=delegation(project, user)).status_code == 200
    assert client.delete(f"/internal/google/selections/{chosen}", headers=delegation(project, user)).status_code == 404
    again = select_one(client, project, user)[0]["id"]
    with sessions() as db:
        db.get(GoogleDriveSelection, again).expires_at = now() - timedelta(seconds=1)
        db.commit()
    assert client.get("/internal/google/selections", headers=delegation(project, user)).json()["selections"] == []


def test_choosing_the_same_file_again_extends_it_instead_of_duplicating(picked):
    client, sessions, _, project, user = picked
    first = select_one(client, project, user)[0]
    second = select_one(client, project, user)[0]
    assert first["id"] == second["id"]
    with sessions() as db:
        assert len(list(db.scalars(select(GoogleDriveSelection)))) == 1


def test_disconnecting_google_invalidates_every_selection_the_user_gave_apps(picked):
    client, sessions, _, project, user = picked
    select_one(client, project, user)
    assert client.request("DELETE", "/api/google/drive", json={}).json() == {"disconnected": True}
    assert client.get("/internal/google/selections", headers=delegation(project, user)).json()["selections"] == []
    with sessions() as db:
        assert db.scalar(select(GoogleDriveSelection)).deleted_at is not None


def test_revoking_for_a_project_only_touches_that_project(picked):
    client, sessions, tenant, project, user = picked
    other, _ = make_project(sessions, tenant)
    select_one(client, project, user)
    token = picker_token(client, other, user)
    client.post("/api/google/picker/selections", json={"token": token, "ids": ["fileAAAAAAAAAA"]})
    with sessions() as db:
        assert drive_selections.revoke_for_project(db, project, "preview") == 1
        db.commit()
    assert client.get("/internal/google/selections", headers=delegation(other, user)).json()["selections"] != []


def test_the_internal_api_is_header_authenticated_so_it_skips_the_cookie_csrf_check_and_nothing_else_does(ready):
    client, sessions, tenant, _ = ready
    project, user = make_project(sessions, tenant)
    foreign = {"Origin": "https://evil.test", **delegation(project, user)}
    # アプリのバックエンドにはCookieもOriginも無い。ヘッダーの委任と合言葉だけで通る。
    assert client.post("/internal/google/picker-sessions", headers=foreign).status_code == 200
    assert client.post("/internal/google/picker-sessions", headers={"Origin": "https://evil.test"}).status_code == 401
    # 利用者のCookieで動く通常のAPIは、従来どおり別のOriginを拒否する。
    assert client.request("DELETE", "/api/google/drive", json={}, headers={"Origin": "https://evil.test"}
                          ).status_code == 403
    assert client.post("/api/google/picker/selections", json={"token": "x", "ids": ["fileAAAAAAAAAA"]},
                       headers={"Origin": "https://evil.test"}).status_code == 403


def test_the_picker_page_sets_the_developer_key_only_when_one_is_configured(ready):
    from backend.api.google_picker import SCRIPT
    assert "if (ctx.api_key) builder.setDeveloperKey(ctx.api_key)" in SCRIPT
    assert "setDeveloperKey(ctx.api_key).setAppId" not in SCRIPT  # 無条件には渡さない


def test_the_context_works_without_an_api_key(ready, monkeypatch):
    client, sessions, tenant, _ = ready
    assert client.put("/api/system/google-drive", json={**VALUES, "picker_api_key": ""}).status_code == 200
    project, user = make_project(sessions, tenant)
    consented(client, tenant)
    body = client.get("/api/google/picker/context", params={"token": picker_token(client, project, user)}).json()
    assert body["api_key"] == "" and body["app_id"] == VALUES["project_number"]
