"""選択を元にした、フォルダ一覧とファイルの取得（アプリ向け内部API）。Googleへの通信は差し替える。"""
import httpx
import pytest
from sqlalchemy import select

from backend.core import drive_files
from backend.core.db import GoogleDriveGrant
from backend.domain import drive_delegation, google_oauth
from backend.tests.test_api import context, login  # noqa: F401
from backend.tests.test_google_oauth import consented, ready  # noqa: F401
from backend.tests.test_google_picker import (SECRET, USER, PROJECT, delegation, make_project, picked,  # noqa: F401
                                              picker_token, select_one)

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SHEET = "application/vnd.google-apps.spreadsheet"
FOLDER = "application/vnd.google-apps.folder"
CHILDREN = [{"id": "childFolder0001", "name": "2025年", "mimeType": FOLDER},
            {"id": "childFile000001", "name": "売上.csv", "mimeType": "text/csv", "size": "12"}]


class Drive:
    """Googleのファイルの世界。メタデータ・一覧・本文を返し、頼まれた内容を記録する。"""
    def __init__(self, monkeypatch):
        self.files = {"fileAAAAAAAAAA": {"id": "fileAAAAAAAAAA", "name": "売上.xlsx", "mimeType": XLSX, "size": "7"},
                      "folderBBBBBBBB": {"id": "folderBBBBBBBB", "name": "請求書フォルダ", "mimeType": FOLDER},
                      "sheetCCCCCCCCC": {"id": "sheetCCCCCCCCC", "name": "集計", "mimeType": SHEET},
                      "bigDDDDDDDDDDD": {"id": "bigDDDDDDDDDDD", "name": "巨大.bin", "mimeType": "application/octet-stream",
                                        "size": str(drive_files.MAX_BYTES + 1)},
                      "childFile000001": CHILDREN[1], "childFolder0001": CHILDREN[0]}
        self.listings, self.opened, self.body = [], [], b"abcdefg"
        self.stream_status, self.stream_headers = 200, {"content-type": "text/csv"}
        monkeypatch.setattr(google_oauth, "_get", self.get)
        monkeypatch.setattr(google_oauth, "open_stream", self.open)

    def get(self, url, token, params):
        if "q" in params:
            self.listings.append(params)
            return httpx.Response(200, json={"files": CHILDREN, "nextPageToken": "next-1"})
        file_id = url.rsplit("/", 1)[-1]
        info = self.files.get(file_id)
        return httpx.Response(200, json=info) if info else httpx.Response(404, json={})

    def open(self, url, token, params):
        self.opened.append((url, token, params))
        response = httpx.Response(self.stream_status, content=self.body, headers=self.stream_headers)
        return response, response.close


@pytest.fixture
def world(picked, monkeypatch):
    client, sessions, tenant, project, user = picked
    drive = Drive(monkeypatch)
    chosen = {item["name"]: item["id"] for item in select_one(
        client, project, user, ("fileAAAAAAAAAA", "folderBBBBBBBB", "sheetCCCCCCCCC", "bigDDDDDDDDDDD"))}
    # picked の drive_get は選択の確認だけに使う。以降は Drive が答える。
    drive.files["fileAAAAAAAAAA"] = {"id": "fileAAAAAAAAAA", "name": "売上.xlsx", "mimeType": XLSX, "size": "7"}
    return client, sessions, project, user, chosen, drive


def url(selection, tail):
    return f"/internal/google/selections/{selection}/{tail}"


def headers(project, user):
    return delegation(project, user)


def test_a_folder_lists_its_children_with_refs_and_never_exposes_drive_ids(world):
    client, _, project, user, chosen, drive = world
    response = client.get(url(chosen["請求書フォルダ"], "children"), headers=headers(project, user))
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["name"] for item in body["items"]] == ["2025年", "売上.csv"] and body["next_page_token"] == "next-1"
    assert body["items"][0]["is_folder"] is True and body["items"][1]["size"] == 12
    assert "childFolder0001" not in response.text and "childFile000001" not in response.text
    assert drive.listings[0]["q"] == "'folderBBBBBBBB' in parents and trashed = false"


def test_the_listing_can_descend_with_a_ref_but_only_within_its_own_selection_and_depth(world):
    client, sessions, project, user, chosen, drive = world
    folder = chosen["請求書フォルダ"]
    sub = client.get(url(folder, "children"), headers=headers(project, user)).json()["items"][0]["ref"]
    assert client.get(url(folder, "children"), params={"ref": sub}, headers=headers(project, user)).status_code == 200
    assert drive.listings[-1]["q"].startswith("'childFolder0001'")
    # 別の選択の参照、改ざん、深すぎる参照は通さない。
    assert client.get(url(chosen["売上.xlsx"], "children"), params={"ref": sub},
                      headers=headers(project, user)).status_code == 400
    assert client.get(url(folder, "children"), params={"ref": sub + "x"}, headers=headers(project, user)).status_code == 400
    deep = drive_delegation.sign_ref(SECRET, folder, "childFolder0001", drive_files.MAX_DEPTH)
    assert client.get(url(folder, "children"), params={"ref": deep}, headers=headers(project, user)).status_code == 422


def test_a_file_selection_cannot_be_listed_and_a_folder_cannot_be_read(world):
    client, _, project, user, chosen, _ = world
    assert client.get(url(chosen["売上.xlsx"], "children"), headers=headers(project, user)).status_code == 422
    assert client.get(url(chosen["請求書フォルダ"], "content"), headers=headers(project, user)).status_code == 422


def test_a_selected_file_is_streamed_with_a_safe_filename_and_the_users_token(world):
    client, _, project, user, chosen, drive = world
    response = client.get(url(chosen["売上.xlsx"], "content"), headers=headers(project, user))
    assert response.status_code == 200 and response.content == b"abcdefg"
    assert "filename*=UTF-8''%E5%A3%B2%E4%B8%8A.xlsx" in response.headers["content-disposition"]
    assert response.headers["cache-control"] == "no-store"
    url_, token, params = drive.opened[0]
    assert url_.endswith("/fileAAAAAAAAAA") and params["alt"] == "media" and token == "ya29.access"
    assert not drive_files._active  # 読み終えたら同時数を返している


def test_a_child_file_is_read_through_its_ref(world):
    client, _, project, user, chosen, drive = world
    folder = chosen["請求書フォルダ"]
    ref = client.get(url(folder, "children"), headers=headers(project, user)).json()["items"][1]["ref"]
    response = client.get(url(folder, "content"), params={"ref": ref}, headers=headers(project, user))
    assert response.status_code == 200 and drive.opened[-1][0].endswith("/childFile000001")


def test_google_files_are_exported_only_to_allowed_formats(world):
    client, _, project, user, chosen, drive = world
    sheet = url(chosen["集計"], "content")
    assert client.get(sheet, headers=headers(project, user)).status_code == 200
    assert drive.opened[-1][0].endswith("/export") and drive.opened[-1][2]["mimeType"] == XLSX  # 既定
    assert client.get(sheet, params={"format": "csv"}, headers=headers(project, user)).status_code == 200
    assert drive.opened[-1][2]["mimeType"] == "text/csv"
    assert client.get(sheet, params={"format": "zip"}, headers=headers(project, user)).status_code == 422
    # 普通のファイルに書き出し形式は指定できない。
    assert client.get(url(chosen["売上.xlsx"], "content"), params={"format": "csv"},
                      headers=headers(project, user)).status_code == 422


def test_oversized_files_are_refused_before_any_byte_is_read(world):
    client, _, project, user, chosen, drive = world
    assert client.get(url(chosen["巨大.bin"], "content"), headers=headers(project, user)).status_code == 413
    assert not drive.opened
    drive.stream_headers = {"content-length": str(drive_files.MAX_BYTES + 1)}  # 大きさを後から名乗る場合
    assert client.get(url(chosen["売上.xlsx"], "content"), headers=headers(project, user)).status_code == 413
    assert not drive_files._active


def test_a_file_unshared_in_google_is_reported_as_unreadable_and_releases_the_slot(world):
    client, _, project, user, chosen, drive = world
    drive.stream_status = 404
    response = client.get(url(chosen["売上.xlsx"], "content"), headers=headers(project, user))
    assert response.status_code == 404 and "共有が外された" in response.json()["error"]
    assert not drive_files._active


def test_too_many_concurrent_downloads_are_refused(world):
    client, _, project, user, chosen, drive = world
    drive_files._active[user] = drive_files.MAX_CONCURRENT
    try:
        assert client.get(url(chosen["売上.xlsx"], "content"), headers=headers(project, user)).status_code == 429
    finally:
        drive_files._active.pop(user, None)


def test_a_revoked_connection_asks_the_app_to_have_the_user_choose_again(world):
    client, sessions, project, user, chosen, _ = world
    from backend.core import google_grants
    google_grants._cache.clear()
    with sessions() as db:
        from backend.core.db import now
        db.scalar(select(GoogleDriveGrant).where(GoogleDriveGrant.user_id == user)).revoked_at = now()
        db.commit()
    response = client.get(url(chosen["売上.xlsx"], "content"), headers=headers(project, user))
    assert response.status_code == 409 and response.headers["x-koyorina-needs-consent"] == "true"


def test_selections_of_another_app_or_user_are_not_readable(world):
    client, sessions, project, user, chosen, _ = world
    other, _ = make_project(sessions, _tenant_of(sessions, project))
    assert client.get(url(chosen["売上.xlsx"], "content"), headers=delegation(other, user)).status_code == 404
    assert client.get(url(chosen["請求書フォルダ"], "children"), headers=delegation(other, user)).status_code == 404


def _tenant_of(sessions, project):
    from backend.core.db import Project
    with sessions() as db:
        return db.get(Project, project).tenant_id


def test_a_stream_that_grows_past_the_limit_fails_instead_of_truncating(monkeypatch):
    """欠けたデータを、正常な応答として渡さない。"""
    monkeypatch.setattr(drive_files, "MAX_BYTES", 10)
    closed, response = [], httpx.Response(200, content=b"x" * 25)
    drive_files._active["u"] = 1
    received = []
    with pytest.raises(drive_files.DriveFileError):
        for chunk in drive_files.stream(response, lambda: closed.append(1), "u"):
            received.append(chunk)
    assert closed == [1] and "u" not in drive_files._active


def test_refs_are_bound_to_one_selection_and_expire():
    other = "3f6a3a0e-1d1f-4b21-8f55-0b8a9b0c2d11"
    token = drive_delegation.sign_ref(SECRET, other, "abc", 2)
    assert drive_delegation.read_ref(SECRET, token, other) == {"f": "abc", "d": 2}
    assert drive_delegation.read_ref(SECRET, token, "00000000-0000-4000-8000-000000000001") is None
    assert drive_delegation.read_ref("another-" + "x" * 32, token, other) is None
    assert drive_delegation._serializer(SECRET, "ref").loads(token, max_age=3600)  # 期限の中では読める
    import itsdangerous
    with pytest.raises(itsdangerous.SignatureExpired):
        drive_delegation._serializer(SECRET, "ref").loads(token, max_age=-1)
