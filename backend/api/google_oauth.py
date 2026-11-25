"""Googleドライブ連携の同意・状態・解除。仕様は docs/google-drive-broker.md §6.1・§7.3・§8。

同意はKoyorina本体のオリジンで行い、アプリのホストはGoogleへ登録しない。
リダイレクト先は、Koyorina内の相対パスだけを受け付ける（任意のURLへ飛ばさない）。
"""
from __future__ import annotations

import hmac
import secrets
import time
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from backend.api.google_drive import system_value, tenant_setting
from backend.api.system_settings import secret_key
from backend.core import google_grants
from backend.core.auth import actor
from backend.core.db import Audit
from backend.domain import google_drive, google_oauth
from backend.domain.roles import tenant_roles

router = APIRouter(prefix="/api/google")
SESSION_KEY = "google_drive_oauth"
STATE_TTL = 600


def safe_return(path: str) -> str:
    """Koyorina内の相対パスだけを通す。//host や \\ を使った外部への誘導を許さない。"""
    parts = urlsplit(path or "")
    if (not path.startswith("/") or path.startswith("//") or "\\" in path or parts.scheme or parts.netloc
            or any(ord(char) < 32 for char in path)):
        return "/"
    return path


def with_result(path: str, result: str) -> str:
    return path + ("&" if "?" in path else "?") + urlencode({"google_drive": result})


def client_for(request: Request, db, user, tenant_id) -> google_drive.Client:
    """このテナントで使えるOAuthクライアント。使えなければ理由つきで拒否する。"""
    if str(tenant_id) not in tenant_roles(db, user):
        raise HTTPException(403, "このテナントの利用者だけが使えます。")
    client = google_drive.resolve_client(system_value(db), tenant_setting(db, tenant_id),
                                         secret_key(request.app.state.settings))
    if client is None:
        raise HTTPException(409, "このテナントではGoogleドライブ連携を使えません。管理者に依頼してください。")
    return client


def redirect_uri(request: Request) -> str:
    return google_drive.callback_url(request.app.state.settings.app_origin)


@router.get("/oauth/start")
def start(tenant_id: UUID, request: Request, return_to: str = "/"):
    with request.app.state.sessions() as db:
        user = actor(request, db)
        client = client_for(request, db, user, tenant_id)
    verifier, challenge = google_oauth.new_pkce()
    state = secrets.token_urlsafe(32)
    request.session[SESSION_KEY] = {"state": state, "verifier": verifier, "tenant_id": str(tenant_id),
                                    "return_to": safe_return(return_to), "exp": time.time() + STATE_TTL}
    return RedirectResponse(google_oauth.authorization_url(client, redirect_uri(request), state, challenge),
                            status_code=303)


@router.get("/oauth/callback")
async def callback(request: Request, code: str = "", state: str = "", error: str = ""):
    saved = request.session.pop(SESSION_KEY, None)  # 使い捨て。失敗しても再利用させない
    if (not saved or time.time() > saved["exp"]
            or not hmac.compare_digest(str(saved["state"]), state)):
        raise HTTPException(400, "同意の手続きが無効か、期限が切れています。最初からやり直してください。")
    back = saved["return_to"]
    if error or not code:
        # 利用者が許可しなかった（access_denied など）。エラーではなく、結果として戻す。
        return RedirectResponse(with_result(back, "denied"), status_code=303)
    settings = request.app.state.settings

    def resolve():
        with request.app.state.sessions() as db:
            user = actor(request, db)
            client = client_for(request, db, user, saved["tenant_id"])
            return user.id, client
    user_id, client = await run_in_threadpool(resolve)
    try:
        tokens = await run_in_threadpool(google_oauth.exchange_code, client, redirect_uri(request), code,
                                         saved["verifier"])
        problem = google_oauth.scope_problem(str(tokens.get("scope", "")))
        if problem:
            # 付与された権限が想定外。受け取ったトークンは使わず、Googleへ返す。
            if tokens.get("refresh_token"):
                await run_in_threadpool(google_oauth.revoke, tokens["refresh_token"])
            raise HTTPException(409, problem)
        subject = await run_in_threadpool(google_oauth.account_id, tokens["access_token"])
    except google_oauth.GoogleError as exc:
        raise HTTPException(502, str(exc)) from None

    def store():
        with request.app.state.sessions() as db:
            google_grants.save(db, user_id, client, tokens, secret_key(settings), subject)
            # トークンも利用者のメールも監査に残さない。
            db.add(Audit(actor_id=user_id, action="google_drive.connected", resource_id=user_id))
            db.commit()
    try:
        await run_in_threadpool(store)
    except google_oauth.GoogleError as exc:
        raise HTTPException(502, str(exc)) from None
    return RedirectResponse(with_result(back, "connected"), status_code=303)


@router.get("/drive")
def drive_status(request: Request, tenant_id: UUID):
    with request.app.state.sessions() as db:
        user = actor(request, db)
        try:
            client = client_for(request, db, user, tenant_id)
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            client = None  # 無効なテナントでも、状態（使えない）を返す
        return {**google_grants.status(db, user.id, client), "available": client is not None}


@router.delete("/drive")
async def drive_disconnect(request: Request):
    settings = request.app.state.settings

    def run():
        with request.app.state.sessions() as db:
            user = actor(request, db)
            removed = google_grants.disconnect(db, [user.id], secret_key(settings))
            db.add(Audit(actor_id=user.id, action="google_drive.disconnected", resource_id=user.id))
            db.commit()
            return removed
    return {"disconnected": bool(await run_in_threadpool(run))}
