"""利用者が貼った、Googleドライブの共有リンクまたはIDから、ファイルIDを取り出す。

リンクを受け付けるのは Google の Drive / Docs のURLだけ。他のホストのURLは、IDに見えても受け付けない
（アプリが別のサイトのURLを持ち込んで、何かを取りに行かせることができないように）。
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

FILE_ID = re.compile(r"^[A-Za-z0-9_-]{10,100}$")
HOSTS = {"drive.google.com", "docs.google.com"}
# /file/d/<id>/view、/document/d/<id>/edit、/spreadsheets/d/<id>、/drive/folders/<id>、/drive/u/0/folders/<id>
PATH = re.compile(r"/(?:d|folders)/([A-Za-z0-9_-]{10,100})(?:/|$)")


def parse(text: str) -> str | None:
    """ファイルID。取り出せなければ None。"""
    value = (text or "").strip()
    if not value or len(value) > 2000 or any(ord(char) < 32 for char in value):
        return None
    if FILE_ID.fullmatch(value):
        return value
    parts = urlsplit(value)
    if parts.scheme != "https" or (parts.hostname or "").lower() not in HOSTS:
        return None
    found = PATH.search(parts.path)
    if found:
        return found.group(1)
    ids = parse_qs(parts.query).get("id", [])
    return ids[0] if len(ids) == 1 and FILE_ID.fullmatch(ids[0]) else None

