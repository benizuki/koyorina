"""Koyorina のブローカーのクライアントの試験。通信は httpx.MockTransport で差し替える（実際には出ない）。"""
import httpx
import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import drive_api
from backend.core.koyorina_drive import DriveClient, DriveError

GRANT = "signed-grant-from-koyorina"


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.setenv("KOYORINA_INTERNAL_URL", "http://koyorina.test")
    monkeypatch.setenv("APP_FORWARD_SECRET", "forward-secret")


def client(handler):
    return DriveClient(GRANT, transport=httpx.MockTransport(handler))


def test_every_call_carries_the_users_grant_and_the_forward_secret():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"confirm_url": "https://koyorina.test/api/google/confirm?token=t"})

    assert client(handler).request_selection("https://drive.google.com/file/d/abc").endswith("token=t")
    request = seen[0]
    assert request.url.path == "/internal/google/selections" and request.method == "POST"
    assert request.headers["X-Forge-Drive-Grant"] == GRANT and request.headers["X-Forge-Auth"] == "forward-secret"


def test_the_file_dialog_is_opened_through_koyorina():
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json={"picker_url": "https://koyorina.test/api/google/picker?token=t"})

    assert client(handler).picker_url().endswith("/api/google/picker?token=t")
    assert seen == [("POST", "/internal/google/picker-sessions")]


def test_without_a_grant_or_a_secret_the_client_refuses_to_start(monkeypatch):
    with pytest.raises(DriveError) as error:
        DriveClient(None)
    assert error.value.status == 401
    monkeypatch.delenv("APP_FORWARD_SECRET")
    with pytest.raises(DriveError):
        DriveClient(GRANT)


def test_the_feature_stops_without_stopping_the_app_when_the_tenant_has_no_drive(monkeypatch):
    monkeypatch.delenv("KOYORINA_INTERNAL_URL")
    with pytest.raises(DriveError) as error:
        DriveClient(GRANT).connection()
    assert error.value.status == 503 and "有効化" in error.value.message


def test_a_lost_connection_asks_the_user_to_choose_again():
    def handler(request):
        return httpx.Response(409, json={"error": "連携が取り消されています。"},
                              headers={"X-Koyorina-Needs-Consent": "true"})

    with pytest.raises(DriveError) as error:
        client(handler).selections()
    assert error.value.needs_consent is True and error.value.status == 409


def test_a_network_failure_is_reported_in_japanese():
    def handler(request):
        raise httpx.ConnectError("boom")

    with pytest.raises(DriveError) as error:
        client(handler).connection()
    assert error.value.status == 502 and "接続できませんでした" in error.value.message


def test_a_listing_passes_only_the_given_cursor_and_ref():
    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        return httpx.Response(200, json={"items": [], "next_page_token": None})

    client(handler).children("s1")
    client(handler).children("s1", ref="r1", page_token="p2")
    assert seen == [{}, {"ref": "r1", "page_token": "p2"}]


def test_read_returns_the_bytes_and_refuses_what_is_too_large():
    body = b"a,b\n1,2\n"
    handler = lambda request: httpx.Response(200, content=body)  # noqa: E731
    assert client(handler).read("s1") == body
    with pytest.raises(DriveError) as error:
        client(handler).read("s1", limit=3)
    assert error.value.status == 413


def test_a_failed_download_surfaces_the_reason_not_the_body():
    handler = lambda request: httpx.Response(404, json={"error": "ファイルを読めません。"})  # noqa: E731
    with pytest.raises(DriveError) as error:
        client(handler).read("s1")
    assert error.value.status == 404 and error.value.message == "ファイルを読めません。"


def screen(monkeypatch, handler):
    """画面から呼ぶルーター。Koyorina への通信だけを差し替える。"""
    monkeypatch.setattr(drive_api, "drive", lambda request: client(handler))
    app = FastAPI()
    app.include_router(drive_api.router)
    return TestClient(app)


def test_the_screen_receives_the_chosen_files_bytes(monkeypatch):
    seen = []

    def handler(request):
        seen.append((request.url.path, dict(request.url.params)))
        return httpx.Response(200, content=b"a,b\n1,2\n", headers={"content-type": "text/csv"})

    response = screen(monkeypatch, handler).get("/api/drive/selections/s1/content", params={"format": "csv"})
    assert response.status_code == 200 and response.content == b"a,b\n1,2\n"
    assert response.headers["cache-control"] == "no-store"
    assert seen == [("/internal/google/selections/s1/content", {"format": "csv"})]


def test_the_screen_is_told_when_the_connection_was_lost_before_any_byte_is_sent(monkeypatch):
    def handler(request):
        return httpx.Response(409, json={"error": "連携が取り消されています。"},
                              headers={"X-Koyorina-Needs-Consent": "true"})

    response = screen(monkeypatch, handler).get("/api/drive/selections/s1/content")
    assert response.status_code == 409 and response.json()["needs_consent"] is True
