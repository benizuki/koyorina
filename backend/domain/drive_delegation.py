"""アプリとKoyorinaの間でGoogleドライブの操作を委ねるための、署名付きの短命トークン。

  grant   … Koyorinaがアプリへ要求を転送するたびに X-Forge-Drive-Grant として付ける。
            アプリはそれをそのままブローカーへ返す。いま要求している利用者・プロジェクトの分だけ使える。
  picker  … ポップアップのPickerを開くためのもの。利用者・プロジェクト・アプリのオリジンに結びつく。

利用者IDをアプリが自己申告する形にしないための仕組み。仕様は docs/google-drive-broker.md §7.1。
"""
from __future__ import annotations

import re
from uuid import UUID

from itsdangerous import BadSignature, URLSafeTimedSerializer

KINDS = ("preview", "published")
GRANT_HEADER = "X-Forge-Drive-Grant"
GRANT_MAX_AGE = 300
PICKER_MAX_AGE = 600
REF_MAX_AGE = 3600


def _serializer(secret: str, purpose: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(secret or "koyorina-local", salt="koyorina-drive-" + purpose)


def _payload(user_id, project_id, kind: str) -> dict:
    if kind not in KINDS:
        raise ValueError("unknown app kind")
    return {"u": str(UUID(str(user_id))), "p": str(UUID(str(project_id))), "k": kind}


def _read(secret: str, purpose: str, token: str, max_age: int) -> dict | None:
    if not token or len(token) > 2000:
        return None
    try:
        data = _serializer(secret, purpose).loads(token, max_age=max_age)
    except BadSignature:
        return None
    try:
        if not isinstance(data, dict) or data.get("k") not in KINDS:
            return None
        UUID(str(data.get("u"))), UUID(str(data.get("p")))
    except ValueError:
        return None
    return data


def sign_grant(secret: str, user_id, project_id, kind: str) -> str:
    return _serializer(secret, "grant").dumps(_payload(user_id, project_id, kind))


def read_grant(secret: str, token: str) -> dict | None:
    return _read(secret, "grant", token, GRANT_MAX_AGE)


def grant_headers(secret: str, user_id, project_id, kind: str) -> dict:
    """転送する要求へ足すヘッダー。署名の鍵が無ければ何も足さない。"""
    if not secret:
        return {}
    return {GRANT_HEADER: sign_grant(secret, user_id, project_id, kind)}


def sign_picker(secret: str, user_id, project_id, kind: str, origin: str) -> str:
    return _serializer(secret, "picker").dumps({**_payload(user_id, project_id, kind), "o": origin})


def sign_confirm(secret: str, user_id, project_id, kind: str, origin: str, file_id: str) -> str:
    """利用者に確認してもらうための、1つのファイル・フォルダに結びついたトークン。"""
    return _serializer(secret, "confirm").dumps({**_payload(user_id, project_id, kind), "o": origin, "f": file_id})


def read_confirm(secret: str, token: str) -> dict | None:
    data = _with_origin(_read(secret, "confirm", token, PICKER_MAX_AGE))
    return data if data is not None and isinstance(data.get("f"), str) else None


def read_picker(secret: str, token: str) -> dict | None:
    return _with_origin(_read(secret, "picker", token, PICKER_MAX_AGE))


def _with_origin(data: dict | None) -> dict | None:
    if data is None or not isinstance(data.get("o"), str) or not re.fullmatch(r"https?://[A-Za-z0-9.:\-]+", data["o"]):
        return None
    return data


def sign_ref(secret: str, selection_id, file_id: str, depth: int) -> str:
    """選択の配下にあるファイル・フォルダを指す、アプリ向けの不透明な参照。

    DriveのファイルIDを、アプリへ直接は渡さない。参照は選択に結びつき、期限があり、
    フォルダを何階層降りたか（depth）を持つ。
    """
    return _serializer(secret, "ref").dumps({"s": str(UUID(str(selection_id))), "f": file_id, "d": int(depth)})


def read_ref(secret: str, token: str, selection_id) -> dict | None:
    """署名・期限・対象の選択が合うときだけ {f: ファイルID, d: 深さ} を返す。"""
    if not token or len(token) > 2000:
        return None
    try:
        data = _serializer(secret, "ref").loads(token, max_age=REF_MAX_AGE)
    except BadSignature:
        return None
    if (not isinstance(data, dict) or data.get("s") != str(selection_id) or not isinstance(data.get("f"), str)
            or not isinstance(data.get("d"), int) or data["d"] < 0):
        return None
    return {"f": data["f"], "d": data["d"]}
