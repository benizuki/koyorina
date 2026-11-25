"""Googleドライブ連携の同意・トークン保管・失効。Googleへの通信は差し替えて、実際には出さない。"""
import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import select

from backend.api.google_oauth import safe_return
from backend.core import google_grants
from backend.core.db import Audit, GoogleDriveGrant
from backend.domain import google_drive, google_oauth
from backend.tests.test_api import context, login  # noqa: F401
from backend.tests.test_google_drive_settings import VALUES, with_key
from backend.tests.test_tenant_admins import two_tenants
from backend.tests.test_tenant_ai import KEY

SCOPE = google_drive.SCOPE
CLIENT = google_drive.Client(VALUES["client_id"], "GOCSPX-test-only-secret", "k", "1")


def test_pkce_challenge_matches_the_verifier():
    verifier, challenge = google_oauth.new_pkce()
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    assert challenge == expected and len(verifier) >= 43 and "=" not in challenge


def test_authorization_url_asks_for_drive_file_only_and_never_carries_the_secret():
    url = google_oauth.authorization_url(CLIENT, "https://forge.test/api/google/oauth/callback", "st", "ch")
    query = parse_qs(urlsplit(url).query)
    assert query["scope"] == [SCOPE] and query["code_challenge_method"] == ["S256"]
    assert query["access_type"] == ["offline"] and query["state"] == ["st"]
    assert "GOCSPX" not in url and "client_secret" not in url


@pytest.mark.parametrize("granted, ok", [
    (SCOPE, True),
    (f"openid email profile {SCOPE} https://www.googleapis.com/auth/userinfo.email", True),
    ("openid email", False),                                            # 許可のチェックを外した
    (f"{SCOPE} https://www.googleapis.com/auth/drive", False),          # 想定外に広い権限
    ("", False),
])
def test_only_the_expected_scopes_are_accepted(granted, ok):
    assert (google_oauth.scope_problem(granted) is None) is ok


@pytest.mark.parametrize("path, expected", [
    ("/projects", "/projects"), ("/a?x=1", "/a?x=1"), ("//evil.example", "/"), ("https://evil.example", "/"),
    ("/\\evil.example", "/"), ("evil", "/"), ("", "/"), ("/ok\nSet-Cookie: x=1", "/"),
])
def test_only_relative_return_paths_are_followed(path, expected):
    assert safe_return(path) == expected


class FakeGoogle:
    """Googleの応答を差し替える。送られた内容を記録し、トークンの値は呼び出し側で確かめる。"""
    def __init__(self, monkeypatch):
        self.posts, self.token = [], {"access_token": "ya29.access", "refresh_token": "1//refresh",
                                       "scope": f"openid {SCOPE}", "expires_in": 3600}
        self.token_status, self.revoked = 200, []

        def post(url, data):
            self.posts.append((url, data))
            if url == google_oauth.REVOKE_URL:
                self.revoked.append(data["token"])
                return httpx.Response(200)
            return httpx.Response(self.token_status, json=self.token)
        monkeypatch.setattr(google_oauth, "_post", post)
        monkeypatch.setattr(google_oauth, "_get", lambda url, token, params: httpx.Response(
            200, json={"user": {"permissionId": "12345"}}))


@pytest.fixture
def ready(context, monkeypatch):
    client, sessions = context
    google_grants._cache.clear()
    first, second, bob = two_tenants(sessions)
    with_key(client)
    login(client)
    assert client.put("/api/system/google-drive", json=VALUES).status_code == 200
    assert client.put(f"/api/tenants/{first}/google-drive", json={"enabled": True}).status_code == 200
    client.second_tenant = second  # 有効にしていないテナント
    return client, sessions, first, FakeGoogle(monkeypatch)


def begin(client, tenant, **extra):
    response = client.get("/api/google/oauth/start", params={"tenant_id": tenant, **extra},
                          follow_redirects=False)
    assert response.status_code == 303, response.text
    return parse_qs(urlsplit(response.headers["location"]).query)["state"][0]


def test_consent_stores_an_encrypted_refresh_token_and_never_exposes_it(ready):
    client, sessions, tenant, google = ready
    state = begin(client, tenant, return_to="/projects")
    response = client.get("/api/google/oauth/callback", params={"code": "auth-code", "state": state},
                          follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/projects?google_drive=connected"
    url, data = google.posts[0]
    assert url == google_oauth.TOKEN_URL and data["code"] == "auth-code" and data["code_verifier"]
    with sessions() as db:
        row = db.scalar(select(GoogleDriveGrant))
        assert row.refresh_token_encrypted != "1//refresh" and "1//refresh" not in row.refresh_token_encrypted
        assert row.google_subject == "12345" and row.revoked_at is None
        audit = " ".join(f"{a.action} {a.detail}" for a in db.scalars(select(Audit)))
        assert "1//refresh" not in audit and "ya29" not in audit and "google_drive.connected" in audit
    status = client.get("/api/google/drive", params={"tenant_id": tenant})
    assert status.json() == {"connected": True, "needs_consent": False, "available": True,
                             "connected_at": status.json()["connected_at"]}
    assert "1//refresh" not in status.text


def test_the_state_is_single_use_and_must_match(ready):
    client, _, tenant, _ = ready
    state = begin(client, tenant)
    assert client.get("/api/google/oauth/callback", params={"code": "c", "state": "forged"},
                      follow_redirects=False).status_code == 400
    # 失敗した試みでも使い捨て。正しいstateで再送しても通らない。
    assert client.get("/api/google/oauth/callback", params={"code": "c", "state": state},
                      follow_redirects=False).status_code == 400
    assert client.get("/api/google/oauth/callback", params={"code": "c", "state": state},
                      follow_redirects=False).status_code == 400


def test_a_denied_consent_comes_back_as_a_result_not_an_error(ready):
    client, sessions, tenant, google = ready
    state = begin(client, tenant)
    response = client.get("/api/google/oauth/callback", params={"error": "access_denied", "state": state},
                          follow_redirects=False)
    assert response.headers["location"] == "/?google_drive=denied" and not google.posts
    with sessions() as db:
        assert db.scalar(select(GoogleDriveGrant)) is None


def test_extra_scopes_or_a_missing_refresh_token_are_not_stored(ready):
    client, sessions, tenant, google = ready
    google.token["scope"] = f"{SCOPE} https://www.googleapis.com/auth/drive"
    response = client.get("/api/google/oauth/callback",
                          params={"code": "c", "state": begin(client, tenant)}, follow_redirects=False)
    assert response.status_code == 409 and google.revoked == ["1//refresh"]  # 受け取ったトークンは返す
    google.token = {"access_token": "ya29.x", "scope": SCOPE}
    response = client.get("/api/google/oauth/callback",
                          params={"code": "c", "state": begin(client, tenant)}, follow_redirects=False)
    assert response.status_code == 502
    with sessions() as db:
        assert db.scalar(select(GoogleDriveGrant)) is None


def test_other_tenants_users_and_disabled_tenants_cannot_start(ready):
    client, sessions, tenant, _ = ready
    other = client.second_tenant
    assert client.get("/api/google/oauth/start", params={"tenant_id": other},
                      follow_redirects=False).status_code == 409
    login(client, "bob@example.com")
    assert client.get("/api/google/oauth/start", params={"tenant_id": tenant},
                      follow_redirects=False).status_code == 403


def consented(client, tenant):
    client.get("/api/google/oauth/callback", params={"code": "c", "state": begin(client, tenant)},
               follow_redirects=False)


def test_access_tokens_are_exchanged_cached_and_revoked_by_google_is_detected(ready):
    client, sessions, tenant, google = ready
    consented(client, tenant)
    google.posts.clear()
    google.token = {"access_token": "ya29.fresh", "expires_in": 3600}
    with sessions() as db:
        user_id = db.scalar(select(GoogleDriveGrant.user_id))
        assert google_grants.access_token(db, user_id, CLIENT, KEY) == "ya29.fresh"
        assert google_grants.access_token(db, user_id, CLIENT, KEY) == "ya29.fresh"
        assert len(google.posts) == 1 and google.posts[0][1]["grant_type"] == "refresh_token"
        # Google側で取り消された（invalid_grant）。印を付け、再同意を求める。
        google_grants._cache.clear()
        google.token, google.token_status = {"error": "invalid_grant"}, 400
        with pytest.raises(google_oauth.NeedsConsent):
            google_grants.access_token(db, user_id, CLIENT, KEY)
        assert db.scalar(select(GoogleDriveGrant)).revoked_at is not None
        with pytest.raises(google_oauth.NeedsConsent):  # 以降はGoogleへ問い合わせない
            google_grants.access_token(db, user_id, CLIENT, KEY)
    assert client.get("/api/google/drive", params={"tenant_id": tenant}).json()["needs_consent"] is True


def test_a_replaced_client_invalidates_existing_grants(ready):
    client, sessions, tenant, _ = ready
    consented(client, tenant)
    other = google_drive.Client("999999999999-zzzzzzzzzzzz1234.apps.googleusercontent.com", "s", "k", "1")
    with sessions() as db:
        user_id = db.scalar(select(GoogleDriveGrant.user_id))
        with pytest.raises(google_oauth.NeedsConsent):
            google_grants.access_token(db, user_id, other, KEY)
        assert google_grants.status(db, user_id, other)["needs_consent"] is True


def test_disconnecting_revokes_at_google_and_deletes_the_grant(ready):
    client, sessions, tenant, google = ready
    consented(client, tenant)
    assert client.request("DELETE", "/api/google/drive", json={}).json() == {"disconnected": True}
    assert google.revoked == ["1//refresh"]
    with sessions() as db:
        assert db.scalar(select(GoogleDriveGrant)) is None
    assert client.get("/api/google/drive", params={"tenant_id": tenant}).json()["connected"] is False


def test_the_grant_is_removed_even_when_google_cannot_be_reached(ready, monkeypatch):
    client, sessions, tenant, _ = ready
    consented(client, tenant)
    monkeypatch.setattr(google_oauth, "_post", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("x")))
    assert client.request("DELETE", "/api/google/drive", json={}).json() == {"disconnected": True}
    with sessions() as db:
        assert db.scalar(select(GoogleDriveGrant)) is None


def test_stopping_or_deleting_a_user_removes_their_google_connection(ready):
    client, sessions, tenant, google = ready
    # bob をテナントの利用者にして、同意させる。
    with sessions() as db:
        from backend.core.db import User, UserTenant, UserTenantRole
        bob = db.scalar(select(User).where(User.email == "bob@example.com"))
        db.add_all([UserTenant(user_id=bob.id, tenant_id=tenant, role="user"),
                    UserTenantRole(user_id=bob.id, tenant_id=tenant, role="user")])
        db.commit()
        bob_id = bob.id
    login(client, "bob@example.com")
    consented(client, tenant)
    login(client)
    body = {"email": "bob@example.com", "role": "member", "enabled": False}
    assert client.patch(f"/api/users/{bob_id}", json=body).status_code == 200
    assert google.revoked == ["1//refresh"]
    with sessions() as db:
        assert db.scalar(select(GoogleDriveGrant).where(GoogleDriveGrant.user_id == bob_id)) is None
