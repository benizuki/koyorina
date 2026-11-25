"""選択を元にした、Googleドライブのフォルダ一覧とファイルの取得。仕様は docs/google-drive-broker.md §7.2。

アプリはDriveのファイルIDもトークンも持たない。ここは、選択に結びついた署名付きの参照（ref）を
解決して、Driveへ読み取りだけを頼む。上限は、アプリの暴走がGoogleのクォータや本体のメモリを
食い尽くさないための枠。
"""
from __future__ import annotations

import threading
from collections import defaultdict
from urllib.parse import quote

from backend.domain import drive_delegation, google_oauth

FILES = "https://www.googleapis.com/drive/v3/files"
MAX_BYTES = 50 * 1024 * 1024        # 1ファイル
MAX_DEPTH = 8                        # フォルダを降りる階層
MAX_PAGE = 100                       # 1回の一覧の件数
MAX_CONCURRENT = 3                   # 利用者あたりの同時ダウンロード
FOLDER = "application/vnd.google-apps.folder"
DOC, SHEET, SLIDES = ("application/vnd.google-apps.document", "application/vnd.google-apps.spreadsheet",
                      "application/vnd.google-apps.presentation")
OFFICE = "application/vnd.openxmlformats-officedocument."
# Google形式は、決めた形式にだけ書き出す。形式の指定はこの一覧のキーで、MIMEを直接は受けない。
EXPORTS = {
    DOC: {"text": "text/plain", "pdf": "application/pdf", "docx": OFFICE + "wordprocessingml.document"},
    SHEET: {"csv": "text/csv", "xlsx": OFFICE + "spreadsheetml.sheet"},
    SLIDES: {"pdf": "application/pdf", "pptx": OFFICE + "presentationml.presentation"},
}
DEFAULT_EXPORT = {DOC: "text", SHEET: "xlsx", SLIDES: "pdf"}


class DriveFileError(Exception):
    """アプリへそのまま返せる、日本語の理由と状態。"""
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


_active: dict[str, int] = defaultdict(int)
_lock = threading.Lock()


def acquire(user_id: str) -> None:
    with _lock:
        if _active[user_id] >= MAX_CONCURRENT:
            raise DriveFileError(429, "同時に読み込めるファイルの数を超えています。少し待ってからやり直してください。")
        _active[user_id] += 1


def release(user_id: str) -> None:
    with _lock:
        _active[user_id] = max(0, _active[user_id] - 1)
        if not _active[user_id]:
            _active.pop(user_id, None)


def _json(token: str, url: str, params: dict) -> dict:
    try:
        response = google_oauth._get(url, token, params)
    except Exception:
        raise DriveFileError(502, "Googleに接続できませんでした。しばらくしてからやり直してください。") from None
    if response.status_code in (403, 404):
        raise DriveFileError(404, "ファイルを読めません。共有が外された、または削除された可能性があります。選び直してください。")
    if response.status_code == 429:
        raise DriveFileError(429, "Googleの利用回数の上限に達しました。しばらくしてからやり直してください。")
    if response.status_code != 200:
        raise DriveFileError(502, "Googleからファイルの情報を取得できませんでした。")
    return response.json()


def metadata(token: str, file_id: str) -> dict:
    return _json(token, f"{FILES}/{quote(file_id, safe='')}",
                 {"fields": "id,name,mimeType,size", "supportsAllDrives": "true"})


def children(token: str, folder_id: str, page_token: str = "", size: int = MAX_PAGE) -> dict:
    """フォルダ直下。Googleの一覧のまま、並びは フォルダ → 名前。"""
    params = {"q": f"'{folder_id}' in parents and trashed = false", "pageSize": str(min(max(size, 1), MAX_PAGE)),
              "fields": "nextPageToken,files(id,name,mimeType,size)", "orderBy": "folder,name",
              "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}
    if page_token:
        params["pageToken"] = page_token
    return _json(token, FILES, params)


def listing(secret: str, selection_id, token: str, folder_id: str, depth: int, page_token: str = "",
            size: int = MAX_PAGE) -> dict:
    """アプリへ返す形。ファイルIDの代わりに、選択に結びついた参照を付ける。"""
    if depth >= MAX_DEPTH:
        raise DriveFileError(422, f"フォルダは{MAX_DEPTH}階層までしか辿れません。")
    body = children(token, folder_id, page_token, size)
    items = []
    for item in body.get("files", []):
        is_folder = item.get("mimeType") == FOLDER
        items.append({"ref": drive_delegation.sign_ref(secret, selection_id, item["id"], depth + 1),
                      "name": str(item.get("name", "")), "mime_type": str(item.get("mimeType", "")),
                      "is_folder": is_folder, "size": int(item["size"]) if str(item.get("size", "")).isdigit() else None})
    return {"items": items, "next_page_token": body.get("nextPageToken")}


def plan(token: str, file_id: str, export: str = "") -> tuple[dict, str, dict]:
    """(メタデータ, URL, パラメータ)。Google形式は許可した形式へ書き出し、それ以外はそのまま取る。"""
    info = metadata(token, file_id)
    mime = info.get("mimeType", "")
    if mime == FOLDER:
        raise DriveFileError(422, "フォルダの内容は取得できません。フォルダ直下の一覧から、ファイルを選んでください。")
    base = f"{FILES}/{quote(file_id, safe='')}"
    if mime in EXPORTS:
        formats = EXPORTS[mime]
        key = export or DEFAULT_EXPORT[mime]
        if key not in formats:
            raise DriveFileError(422, "この種類のファイルは、次の形式にだけ書き出せます: " + "、".join(formats))
        return info, base + "/export", {"mimeType": formats[key]}
    if mime.startswith("application/vnd.google-apps."):
        raise DriveFileError(422, "この種類のGoogleファイルは読み込めません（ドキュメント・スプレッドシート・スライドに対応）。")
    if export:
        raise DriveFileError(422, "このファイルは書き出しの形式を指定できません。")
    size = info.get("size")
    if str(size or "").isdigit() and int(size) > MAX_BYTES:
        raise DriveFileError(413, f"ファイルが大きすぎます（上限 {MAX_BYTES // (1024 * 1024)}MB）。")
    return info, base, {"alt": "media", "supportsAllDrives": "true"}


def open_content(token: str, url: str, params: dict):
    """(応答, 閉じる関数)。上限を超える本文は、読み始める前にContent-Lengthで断る。"""
    try:
        response, close = google_oauth.open_stream(url, token, params)
    except google_oauth.GoogleError as exc:
        raise DriveFileError(502, str(exc)) from None
    if response.status_code != 200:
        close()
        if response.status_code in (403, 404):
            raise DriveFileError(404, "ファイルを読めません。共有が外された、または削除された可能性があります。")
        if response.status_code == 429:
            raise DriveFileError(429, "Googleの利用回数の上限に達しました。しばらくしてからやり直してください。")
        # 書き出しが大きすぎるときも、ここへ来る。
        raise DriveFileError(502, "Googleからファイルを取得できませんでした。")
    length = response.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_BYTES:
        close()
        raise DriveFileError(413, f"ファイルが大きすぎます（上限 {MAX_BYTES // (1024 * 1024)}MB）。")
    return response, close


def stream(response, close, user_id: str):
    """本文を流す。上限を超えたら打ち切り、最後に必ず閉じて、同時数を返す。"""
    total = 0
    try:
        for chunk in response.iter_bytes(65536):
            total += len(chunk)
            if total > MAX_BYTES:
                # 書き出しなど、大きさが先に分からないもの。黙って切り詰めると、欠けたデータを
                # 正常な応答として受け取ってしまう。例外にして、転送を異常終了させる。
                raise DriveFileError(413, "ファイルが大きすぎます。")
            yield chunk
    finally:
        close()
        release(user_id)


def content_disposition(name: str, fallback: str = "file") -> str:
    safe = "".join(ch for ch in name if ch.isprintable() and ch not in '\\/"\r\n;') or fallback
    return f"attachment; filename*=UTF-8''{quote(safe)}"
