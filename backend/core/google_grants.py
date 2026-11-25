"""利用者のGoogleドライブ連携（grant）の保存・アクセストークンの取得・解除。

アクセストークンはプロセス内に短時間だけ置く。DB・ログ・応答には出さない。
"""
from __future__ import annotations

import logging
import threading
import time

from sqlalchemy import select

from backend.core import drive_selections, secret_box
from backend.core.db import Audit, GoogleDriveGrant, now
from backend.domain import google_drive, google_oauth

logger = logging.getLogger("koyorina.google-drive")
_cache: dict[str, tuple[str, float]] = {}
_lock = threading.Lock()
MARGIN = 60  # 期限のこの秒数前に作り直す


def _key(user_id, client_id: str) -> str:
    return f"{user_id}:{client_id}"


def _forget(user_id: str, client_id: str | None = None) -> None:
    """キャッシュを捨てる。client_id を省くと、その利用者の全クライアント分。"""
    with _lock:
        if client_id is not None:
            _cache.pop(_key(user_id, client_id), None)
            return
        for key in [k for k in _cache if k.startswith(f"{user_id}:")]:
            _cache.pop(key, None)


def save(db, user_id: str, client: google_drive.Client, tokens: dict, secret_key: str,
         subject: str | None) -> None:
    """同意の結果を保存する。再同意なら上書きし、取り消しの印を外す。"""
    refresh = tokens.get("refresh_token")
    if not refresh:
        raise google_oauth.GoogleError("Googleから連携の情報を受け取れませんでした。もう一度同意してください。")
    row = (db.get(GoogleDriveGrant, (str(user_id), client.client_id))
           or GoogleDriveGrant(user_id=str(user_id), client_id=client.client_id))
    row.scope = str(tokens.get("scope", ""))[:500]
    row.refresh_token_encrypted = secret_box.seal(secret_key, refresh)
    row.google_subject, row.revoked_at, row.created_at = subject, None, now()
    db.add(row)
    _forget(user_id, client.client_id)


def _usable(row: GoogleDriveGrant | None) -> bool:
    """いまの読み取りに使える同意か。求めるスコープが変わったら、以前の同意は取り直す。"""
    return bool(row and row.revoked_at is None and google_drive.SCOPE in row.scope.split())


def status(db, user_id: str, client: google_drive.Client | None) -> dict:
    """連携の状態。needs_consent は、同意し直しが要る（未同意・取り消し・クライアント入れ替え）。"""
    row = db.get(GoogleDriveGrant, (str(user_id), client.client_id)) if client is not None else None
    usable = _usable(row)
    return {"connected": usable, "needs_consent": not usable,
            "connected_at": row.created_at.isoformat() if row and usable else None}


def access_token(db, user_id: str, client: google_drive.Client, secret_key: str) -> str:
    """利用者のアクセストークン。使えなければ NeedsConsent。"""
    with _lock:
        cached = _cache.get(_key(user_id, client.client_id))
    if cached and cached[1] - MARGIN > time.monotonic():
        return cached[0]
    row = db.get(GoogleDriveGrant, (str(user_id), client.client_id))
    if not _usable(row):
        raise google_oauth.NeedsConsent("Googleドライブの連携が必要です。")
    try:
        refresh = secret_box.open_(secret_key, row.refresh_token_encrypted)
    except secret_box.SecretBoxUnavailable:
        raise google_oauth.NeedsConsent("保存済みの連携を開けません。もう一度同意してください。") from None
    try:
        token, lifetime = google_oauth.refresh_access_token(client, refresh)
    except google_oauth.NeedsConsent:
        row.revoked_at = now()
        db.add(Audit(actor_id=str(user_id), action="google_drive.revoked_by_google", resource_id=str(user_id)))
        db.commit()
        _forget(user_id, client.client_id)
        raise
    with _lock:
        _cache[_key(user_id, client.client_id)] = (token, time.monotonic() + lifetime)
    return token


def disconnect(db, user_ids, secret_key: str) -> int:
    """連携を解除する。Koyorina側の削除を確実にし、Google側の失効は試みるだけ（失敗は記録して続ける）。

    戻り値は削除した件数。呼び出し側がコミットする。
    """
    count = 0
    for row in db.scalars(select(GoogleDriveGrant).where(GoogleDriveGrant.user_id.in_([str(i) for i in user_ids]))):
        try:
            if not google_oauth.revoke(secret_box.open_(secret_key, row.refresh_token_encrypted)):
                logger.warning("google revoke failed (token kept out of logs)")
        except secret_box.SecretBoxUnavailable:
            logger.warning("stored grant could not be opened for revocation")
        _forget(row.user_id, row.client_id)
        db.delete(row)
        count += 1
    # 連携が無くなれば、その人がアプリへ渡していた選択も無効にする。
    drive_selections.revoke_for_users(db, user_ids)
    return count
