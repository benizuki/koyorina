"""共有リンク／IDでの指定、接続のポップアップ、テナントごとのクライアントでの連携。"""
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import select

from backend.core import google_grants
from backend.core.db import Audit, GoogleDriveGrant
from backend.domain import drive_delegation, drive_reference, google_oauth
from backend.tests.test_api import context, login  # noqa: F401
from backend.tests.test_google_drive_settings import OWN
from backend.tests.test_google_oauth import begin, consented, ready  # noqa: F401
from backend.tests.test_google_picker import SECRET, delegation, make_project

ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz012345"


@pytest.mark.parametrize("text, expected", [
    (ID, ID),
    (f"  {ID}\n", ID),
    (f"https://drive.google.com/file/d/{ID}/view?usp=sharing", ID),
    (f"https://drive.google.com/drive/folders/{ID}?usp=drive_link", ID),
    (f"https://drive.google.com/drive/u/0/folders/{ID}", ID),
    (f"https://docs.google.com/spreadsheets/d/{ID}/edit?usp=drive_link", ID),
    (f"https://docs.google.com/document/d/{ID}", ID),
    (f"https://drive.google.com/open?id={ID}", ID),
    (f"https://drive.google.com/uc?id={ID}&export=download", ID),
])
def test_drive_links_and_ids_are_understood(text, expected):
    assert drive_reference.parse(text) == expected


@pytest.mark.parametrize("text", [
    "", "   ", "short", f"http://drive.google.com/file/d/{ID}/view",           # http
    f"https://evil.example/file/d/{ID}/view", f"https://drive.google.com.evil.example/file/d/{ID}",
    f"https://evil.example/?id={ID}", "https://drive.google.com/", "https://drive.google.com/drive/my-drive",
    f"https://drive.google.com/open?id={ID}&id={ID}x", f"{ID}\n../../etc", "x" * 3000, f"javascript:{ID}",
])
def test_other_hosts_and_malformed_values_are_not_accepted(text):
    assert drive_reference.parse(text) is None


@pytest.fixture
def linked(ready, monkeypatch):
    client, sessions, tenant, google = ready
    project, user = make_project(sessions, tenant)
    consented(client, tenant)
    world = {"files": {ID: {"id": ID, "name": "請求書フォルダ", "mimeType": "application/vnd.google-apps.folder"}},
             "asked": []}

    def get(url, token, params):
        file_id = url.rsplit("/", 1)[-1]
        world["asked"].append((file_id, token))
        info = world["files"].get(file_id)
        return httpx.Response(200, json=info) if info else httpx.Response(404, json={})
    monkeypatch.setattr(google_oauth, "_get", get)
    return client, sessions, tenant, project, user, world


def ask(client, project, user, reference):
    return client.post("/internal/google/selections", json={"reference": reference},
                       headers=delegation(project, user))


def token_of(response):
    assert response.status_code == 200, response.text
    return response.json()["confirm_url"].split("token=")[1]


def allow(client, token):
    return client.post("/api/google/confirm", json={"token": token})


def listed(client, project, user, kind="preview"):
    return client.get("/internal/google/selections", headers=delegation(project, user, kind)).json()["selections"]


def test_an_app_alone_can_neither_select_a_file_nor_learn_anything_about_it(linked):
    """drive.readonly は利用者のDrive全体に届く。アプリがIDを知っているだけでは、読めてはいけない。"""
    client, _, _, project, user, world = linked
    known = ask(client, project, user, ID)
    unknown = ask(client, project, user, "ZZZZZZZZZZZZZZZZZZ")
    assert known.status_code == unknown.status_code == 200           # 有無を区別して返さない
    assert "請求書フォルダ" not in known.text and world["asked"] == []  # Googleへも問い合わせない
    assert listed(client, project, user) == []                       # 指定は成立していない
    # アプリのバックエンドは、確認のトークンを持っていても自分では許可できない（別のOriginは拒否）。
    forged = client.post("/api/google/confirm", json={"token": token_of(known)},
                         headers={"Origin": f"https://{project}-dev.forge.test"})
    assert forged.status_code == 403 and listed(client, project, user) == []


def test_the_user_confirms_on_koyorina_and_only_then_the_app_may_read(linked):
    client, sessions, _, project, user, world = linked
    token = token_of(ask(client, project, user, f"https://drive.google.com/drive/folders/{ID}?usp=drive_link"))
    page = client.get("/api/google/confirm", params={"token": token})
    assert page.status_code == 200 and "/api/google/confirm.js" in page.text
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]   # 重ねて押させない
    shown = client.get("/api/google/confirm/context", params={"token": token}).json()
    assert shown == {"origin": f"https://{project}-dev.forge.test", "app_name": "取込",
                     "name": "請求書フォルダ", "is_folder": True}
    assert listed(client, project, user) == []                       # 見ただけでは成立しない
    response = allow(client, token)
    assert response.status_code == 200 and ID not in response.text
    assert [item["name"] for item in listed(client, project, user)] == ["請求書フォルダ"]
    assert all(used == "ya29.access" for _, used in world["asked"])   # 利用者本人のトークンで確かめた
    assert allow(client, token).json()["selections"][0]["id"] == response.json()["selections"][0]["id"]
    with sessions() as db:
        audit = " ".join(f"{row.action} {row.detail}" for row in db.scalars(select(Audit)))
        assert "via=link" in audit and "請求書" not in audit and ID not in audit


def test_only_the_person_who_was_asked_can_confirm(linked):
    client, _, _, project, user, _ = linked
    token = token_of(ask(client, project, user, ID))
    assert client.get("/api/google/confirm", params={"token": "forged"}).status_code == 400
    # Picker用・接続用のトークンでは確認できない（用途を取り違えさせない）。
    other = drive_delegation.sign_picker(SECRET, user, project, "preview", "https://a.forge.test")
    assert allow(client, other).status_code == 400
    login(client, "bob@example.com")
    assert client.get("/api/google/confirm/context", params={"token": token}).status_code == 403
    assert allow(client, token).status_code == 403


def test_a_file_the_user_cannot_open_is_refused_at_confirmation(linked):
    client, _, _, project, user, _ = linked
    token = token_of(ask(client, project, user, "https://drive.google.com/file/d/ZZZZZZZZZZZZZZZZZZ/view"))
    refused = allow(client, token)
    assert refused.status_code == 404 and "開けませんでした" in refused.json()["error"]
    assert listed(client, project, user) == []


def test_bad_input_shortcuts_and_the_selection_limit_are_refused(linked, monkeypatch):
    client, _, _, project, user, world = linked
    assert ask(client, project, user, "https://evil.example/file/d/" + ID).status_code == 422
    assert ask(client, project, user, "とりあえずこれ").status_code == 422
    assert client.post("/internal/google/selections", json={"reference": ID, "extra": 1},
                       headers=delegation(project, user)).status_code == 422
    world["files"]["SHORTCUTSHORTCUT1"] = {"id": "SHORTCUTSHORTCUT1", "name": "ショートカット",
                                           "mimeType": "application/vnd.google-apps.shortcut"}
    assert allow(client, token_of(ask(client, project, user, "SHORTCUTSHORTCUT1"))).status_code == 422
    monkeypatch.setattr("backend.api.google_picker.MAX_ACTIVE_SELECTIONS", 1)
    first = token_of(ask(client, project, user, ID))
    assert allow(client, first).status_code == 200
    assert allow(client, first).status_code == 200                   # 同じものの期限の延長は、上限に数えない
    world["files"]["OTHERFILE123456"] = {"id": "OTHERFILE123456", "name": "別", "mimeType": "text/csv"}
    assert allow(client, token_of(ask(client, project, user, "OTHERFILE123456"))).status_code == 422


def test_without_consent_the_confirmation_leads_through_consent_first(ready):
    client, sessions, tenant, _ = ready
    project, user = make_project(sessions, tenant)
    token = token_of(ask(client, project, user, ID))
    first = client.get("/api/google/confirm", params={"token": token}, follow_redirects=False)
    assert first.status_code == 303 and first.headers["location"].startswith("/api/google/oauth/start")
    back = parse_qs(urlsplit(first.headers["location"]).query)["return_to"][0]
    assert back == f"/api/google/confirm?token={token}"              # 同意のあと、確認へ戻る
    assert allow(client, token).status_code == 409


def test_a_consent_given_for_another_scope_must_be_given_again(linked):
    """以前の drive.file の同意のままでは、読み取れない。連携済みとして扱わず、取り直す。"""
    client, sessions, tenant, project, user, _ = linked
    google_grants._cache.clear()
    with sessions() as db:
        db.scalar(select(GoogleDriveGrant)).scope = "openid https://www.googleapis.com/auth/drive.file"
        db.commit()
    assert client.get("/api/google/drive", params={"tenant_id": tenant}).json()["needs_consent"] is True
    assert client.get("/internal/google/connection", headers=delegation(project, user)).json()["connected"] is False
    assert allow(client, token_of(ask(client, project, user, ID))).status_code == 409


def test_the_connection_endpoint_tells_whether_to_open_the_connect_popup(ready):
    client, sessions, tenant, _ = ready
    project, user = make_project(sessions, tenant)
    before = client.get("/internal/google/connection", headers=delegation(project, user)).json()
    assert before["connected"] is False
    data = drive_delegation.read_picker(SECRET, before["connect_url"].split("token=")[1])
    assert data["o"] == f"https://{project}-dev.forge.test" and data["u"] == user
    consented(client, tenant)
    assert client.get("/internal/google/connection", headers=delegation(project, user)).json()["connected"] is True


def test_the_connect_popup_sends_the_user_to_consent_then_tells_the_app_origin_only(ready):
    client, sessions, tenant, _ = ready
    project, user = make_project(sessions, tenant)
    token = client.get("/internal/google/connection", headers=delegation(project, user)
                       ).json()["connect_url"].split("token=")[1]
    first = client.get("/api/google/connect", params={"token": token}, follow_redirects=False)
    assert first.status_code == 303 and first.headers["location"].startswith("/api/google/oauth/start")
    assert client.get("/api/google/connect/context", params={"token": token}).status_code == 409  # まだ未同意
    consented(client, tenant)
    page = client.get("/api/google/connect", params={"token": token})
    assert page.status_code == 200 and "/api/google/connect.js" in page.text
    body = client.get("/api/google/connect/context", params={"token": token}).json()
    assert body == {"origin": f"https://{project}-dev.forge.test"}          # アクセストークンは渡さない
    script = client.get("/api/google/connect.js").text
    assert "koyorina.drive.connected" in script and "ctx.origin" in script
    # 本人以外、改ざんしたリンクは通さない。
    assert client.get("/api/google/connect/context", params={"token": "forged"}).status_code == 400
    login(client, "bob@example.com")
    assert client.get("/api/google/connect/context", params={"token": token}).status_code == 403


def test_each_tenants_client_has_its_own_connection_and_they_do_not_overwrite_each_other(ready):
    client, sessions, tenant, google = ready
    second = client.second_tenant
    assert client.put(f"/api/tenants/{second}/google-drive", json=OWN).status_code == 200
    consented(client, tenant)                                    # システム共通のクライアント
    client.get("/api/google/oauth/callback", params={"code": "c", "state": begin(client, second)},
               follow_redirects=False)                           # テナント専用のクライアント
    with sessions() as db:
        rows = list(db.scalars(select(GoogleDriveGrant)))
        assert len(rows) == 2 and {row.client_id for row in rows} == {
            "123456789012-abcdefghij1234.apps.googleusercontent.com", OWN["client_id"]}
    assert client.get("/api/google/drive", params={"tenant_id": tenant}).json()["connected"] is True
    assert client.get("/api/google/drive", params={"tenant_id": second}).json()["connected"] is True
    # 同意の取得には、そのテナントのクライアントIDを使っている。
    consent = [data for url, data in google.posts if url == google_oauth.TOKEN_URL and "code" in data]
    assert [data["client_id"] for data in consent] == ["123456789012-abcdefghij1234.apps.googleusercontent.com",
                                                      OWN["client_id"]]
    assert client.request("DELETE", "/api/google/drive", json={}).json() == {"disconnected": True}
    with sessions() as db:
        assert db.scalar(select(GoogleDriveGrant)) is None  # 解除は、全クライアント分
    assert google.revoked.count("1//refresh") == 2
