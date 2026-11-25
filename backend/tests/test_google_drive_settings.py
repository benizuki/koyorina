"""Googleドライブ連携の設定。クライアントはシステム共通、テナントは有効/無効だけ。"""
import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import select

from backend.core import secret_box
from backend.core.db import Audit, SystemSetting
from backend.domain import google_drive
from backend.tests.test_api import context, login  # noqa: F401
from backend.tests.test_tenant_admins import two_tenants
from backend.tests.test_tenant_ai import KEY

VALUES = {"enabled": True, "client_id": "123456789012-abcdefghij1234.apps.googleusercontent.com",
          "client_secret": "GOCSPX-test-only-secret", "picker_api_key": "AIzaSyTestOnlyKey0123456789",
          "project_number": "123456789012"}


TENANT_ON = google_drive.tenant_values(None) | {"enabled": True}
TENANT_OFF = google_drive.tenant_values(None)


def saved(values=None, previous=None):
    return google_drive.apply(previous, google_drive.SystemGoogleDriveInput(**{**VALUES, **(values or {})}), KEY)


@pytest.mark.parametrize("change, message", [
    ({"client_id": "abc"}, "OAuthクライアントID"),
    ({"client_id": ""}, "OAuthクライアントID"),
    ({"picker_api_key": "short"}, "APIキー"),
    ({"project_number": "12ab"}, "プロジェクト番号"),
    ({"client_secret": "with space secret"}, "シークレット"),
])
def test_settings_are_checked(change, message):
    with pytest.raises(ValidationError, match=message):
        google_drive.SystemGoogleDriveInput(**{**VALUES, **change})


def test_the_picker_api_key_is_optional_but_checked_when_given():
    value = saved({"picker_api_key": "", "project_number": ""})
    assert value["picker_api_key"] == "" and google_drive.available(value, TENANT_ON)
    client = google_drive.resolve_client(value, TENANT_ON, KEY)
    assert client.picker_api_key == "" and client.project_number == ""
    with pytest.raises(ValidationError, match="APIキー"):
        google_drive.SystemGoogleDriveInput(**{**VALUES, "picker_api_key": "short"})


def test_a_disabled_setting_may_be_incomplete_but_never_malformed():
    google_drive.SystemGoogleDriveInput(enabled=False)
    with pytest.raises(ValidationError, match="OAuthクライアントID"):
        google_drive.SystemGoogleDriveInput(enabled=False, client_id="nonsense")


def test_secret_is_encrypted_and_never_shown():
    value = saved()
    assert "GOCSPX" not in str(value) and secret_box.open_(KEY, value["client_secret_encrypted"]) == VALUES["client_secret"]
    shown = google_drive.visible(value, "https://forge.test/", KEY)
    assert "GOCSPX" not in str(shown) and "client_secret_encrypted" not in shown
    assert shown["client_secret_configured"] is True and shown["secrets_available"] is True
    assert shown["redirect_uri"] == "https://forge.test/api/google/oauth/callback"
    # 読み取りだけ。書き込みや共有の変更はできない。
    assert shown["scope"] == "https://www.googleapis.com/auth/drive.readonly" == google_drive.SCOPE


def test_secret_is_kept_when_not_sent_and_dropped_when_the_client_changes():
    first = saved()
    kept = saved({"client_secret": None, "picker_api_key": "AIzaSyAnotherKey0123456789"}, first)
    assert kept["client_secret_encrypted"] == first["client_secret_encrypted"]
    other = "999999999999-zzzzzzzzzzzz1234.apps.googleusercontent.com"
    with pytest.raises(google_drive.GoogleDriveError, match="シークレットを入力"):
        saved({"client_secret": None, "client_id": other}, first)
    assert saved({"client_id": other, "client_secret": "GOCSPX-other-secret"}, first)["client_id"] == other


def test_enabling_needs_a_secret_and_a_key_for_it():
    with pytest.raises(google_drive.GoogleDriveError, match="シークレットを入力"):
        saved({"client_secret": None})
    with pytest.raises(google_drive.GoogleDriveError, match="TENANT_SECRET_KEY"):
        google_drive.apply(None, google_drive.SystemGoogleDriveInput(**VALUES), "")


def test_the_client_is_available_only_when_the_tenant_is_on_and_a_client_exists():
    value = saved()
    assert google_drive.available(value, TENANT_ON) and not google_drive.available(value, TENANT_OFF)
    assert not google_drive.available(None, TENANT_ON) and not google_drive.available(value, None)
    assert not google_drive.available(saved({"enabled": False}), TENANT_ON)
    client = google_drive.resolve_client(value, TENANT_ON, KEY)
    assert client.client_id == VALUES["client_id"] and client.client_secret == VALUES["client_secret"]
    assert google_drive.resolve_client(value, TENANT_OFF, KEY) is None
    # 鍵を入れ替えて開けなくなったシークレットは使わない（連携だけが止まる）。
    assert google_drive.resolve_client(value, TENANT_ON, "another-key-" + "x" * 32) is None


OWN = {"enabled": True, "own_client": True, "client_id": "555555555555-ownclientowncl12.apps.googleusercontent.com",
       "client_secret": "GOCSPX-tenant-own-secret"}


def own_row(previous=None, **change):
    from types import SimpleNamespace
    row = previous or SimpleNamespace(enabled=False, own_client=False, client_id="", client_secret_encrypted=None,
                                      picker_api_key="", project_number="")
    google_drive.apply_tenant(row, google_drive.TenantGoogleDriveInput(**{**OWN, **change}), KEY)
    return row


def test_a_tenants_own_client_wins_over_the_system_one_and_works_without_it():
    row = own_row()
    tenant = google_drive.tenant_values(row)
    assert google_drive.resolve_client(saved(), tenant, KEY).client_id == OWN["client_id"]
    assert google_drive.resolve_client(saved(), tenant, KEY).client_secret == OWN["client_secret"]
    # システム共通が未設定・無効でも、テナントのクライアントだけで使える（組織ごとに審査なしで運用できる）。
    assert google_drive.available(None, tenant) and google_drive.available(saved({"enabled": False}), tenant)
    # 専用のクライアントを使わない設定にすると、持っていた値は消える。
    row = own_row(row, own_client=False, client_id="", client_secret=None)
    assert row.client_id == "" and row.client_secret_encrypted is None
    assert google_drive.resolve_client(saved(), google_drive.tenant_values(row), KEY).client_id == VALUES["client_id"]


def test_a_tenants_own_secret_is_kept_when_not_sent_and_dropped_when_the_client_changes():
    row = own_row()
    kept = row.client_secret_encrypted
    own_row(row, client_secret=None, project_number="123456789012")
    assert row.client_secret_encrypted == kept and row.project_number == "123456789012"
    with pytest.raises(google_drive.GoogleDriveError, match="シークレット"):
        own_row(row, client_id="666666666666-anotherclient123.apps.googleusercontent.com", client_secret=None)
    with pytest.raises(ValidationError, match="クライアントID"):
        google_drive.TenantGoogleDriveInput(enabled=True, own_client=True)


def test_tenant_view_never_shows_a_secret_and_names_the_client_to_allow():
    off = google_drive.tenant_visible(None, None, "https://forge.test", KEY)
    assert off["available"] is False and off["effective_client_id"] == "" and off["system_enabled"] is False
    system = google_drive.tenant_visible(saved(), TENANT_ON, "https://forge.test", KEY)
    assert system["available"] and system["effective_client_id"] == VALUES["client_id"] and system["own_client"] is False
    own = google_drive.tenant_visible(saved(), google_drive.tenant_values(own_row()), "https://forge.test", KEY)
    assert own["effective_client_id"] == OWN["client_id"] and own["client_secret_configured"] is True
    assert "GOCSPX" not in str(own) and "client_secret_encrypted" not in own
    assert own["redirect_uri"] == "https://forge.test/api/google/oauth/callback"


def with_key(client):
    client.app.state.settings = client.app.state.settings.model_copy(update={"tenant_secret_key": SecretStr(KEY)})


def test_api_system_and_tenant_flow(context):
    client, sessions = context
    first, second, _ = two_tenants(sessions)
    with_key(client)
    login(client)
    assert client.get("/api/system/google-drive").json()["enabled"] is False
    # 使えるクライアントが無い間は、テナントは有効にできない。
    assert client.put(f"/api/tenants/{first}/google-drive", json={"enabled": True}).status_code == 409
    response = client.put("/api/system/google-drive", json=VALUES)
    assert response.status_code == 200, response.text
    assert VALUES["client_secret"] not in response.text and response.json()["client_secret_configured"]
    response = client.put(f"/api/tenants/{first}/google-drive", json={"enabled": True})
    assert response.status_code == 200 and response.json()["available"] is True
    assert client.get(f"/api/tenants/{second}/google-drive").json()["available"] is False
    # 秘密を送らない更新では、前のシークレットが残る。
    kept = {k: v for k, v in VALUES.items() if k != "client_secret"}
    assert client.put("/api/system/google-drive", json=kept).json()["client_secret_configured"] is True
    with sessions() as db:
        actions = {row.action: row.detail for row in db.scalars(select(Audit))}
        assert actions["tenant.google_drive_updated"] == "enabled=True; own_client=False"
        assert VALUES["client_secret"] not in str(actions) and "system.google_drive_updated" in actions
        assert db.get(SystemSetting, google_drive.KEY) is not None


def test_api_rejects_bad_input_in_japanese_and_other_users(context):
    client, sessions = context
    first, _, _ = two_tenants(sessions)
    with_key(client)
    login(client, "bob@example.com")
    assert client.get("/api/system/google-drive").status_code == 403
    assert client.put(f"/api/tenants/{first}/google-drive", json={"enabled": True}).status_code == 403
    login(client)
    response = client.put("/api/system/google-drive", json={**VALUES, "client_id": "bad"})
    assert response.status_code == 422 and "OAuthクライアントID" in response.json()["error"]


def test_api_a_tenant_can_use_its_own_client_even_when_the_system_has_none(context):
    client, sessions = context
    first, second, _ = two_tenants(sessions)
    with_key(client)
    login(client)
    response = client.put(f"/api/tenants/{first}/google-drive", json=OWN)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["available"] is True and body["effective_client_id"] == OWN["client_id"]
    assert OWN["client_secret"] not in response.text and body["client_secret_configured"] is True
    assert client.get(f"/api/tenants/{second}/google-drive").json()["available"] is False
    # 専用のクライアントを選んだのにシークレットが無い、形式が違う、は日本語で断る。
    bad = client.put(f"/api/tenants/{second}/google-drive", json={**OWN, "client_secret": None})
    assert bad.status_code == 422 and "シークレット" in bad.json()["error"]
    bad = client.put(f"/api/tenants/{second}/google-drive", json={**OWN, "client_id": "nope"})
    assert bad.status_code == 422 and "クライアントID" in bad.json()["error"]
