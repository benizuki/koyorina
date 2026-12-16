"""Koyorina本体のログインを、生成アプリ専用ホストへ引き渡す。

1. アプリ側ホストでCookieが無い → Koyorina本体の /auth/app-handoff へ（core/app_session）
2. 本体: 今のセッションで本人と権限を確かめ、60秒だけ有効な1回限りのトークンをDBに記録する
3. アプリ側ホストの /__koyorina/handoff へ戻す。トークンはURLのフラグメントに置く
   （フラグメントはサーバーへ送られないので、ロードバランサーやプロキシのログに残らない）
4. アプリ側ホストのページがフラグメントを読み、POSTの本文で送り直す。トークンを使い切り、
   そのホスト専用のCookieを発行する。Cookieには本体のログインIDを含め、本体でログアウトすると
   効かなくなる（core/login_sessions）
5. 元のパスへ戻る。以降の権限確認はプロキシが要求ごとにDBで行う

本体のセッションCookieそのものは、アプリ側ホストへは一切渡らない。
"""
import secrets
from urllib.parse import parse_qs, urlencode
from uuid import UUID
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, Response
from backend.api.app_proxy import notice, previewable
from backend.api.published_proxy import viewable
from backend.core import login_sessions
from backend.core.app_session import cookie_name, entrance, origin_of, placement
from backend.core.auth import actor
from backend.core.db import User
from backend.domain import app_hosts

router = APIRouter()
NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
FAILED = "ログインの引き継ぎに失敗しました。Koyorinaの画面からアプリを開き直してください。"
# 本文はトークンと戻り先だけ。大きな本文は読まない。
MAX_BODY = 4096


@router.get("/auth/app-handoff", include_in_schema=False)
def handoff(project: UUID, kind: str, request: Request, next: str = ""):
    settings = request.app.state.settings
    if kind not in app_hosts.KINDS or placement(request) is not None:
        raise HTTPException(404, "見つかりません。")
    with request.app.state.sessions() as db:
        try:
            user = actor(request, db)
        except HTTPException as exc:
            if exc.status_code != 401:
                raise
            return notice(f'<a href="{settings.app_origin}/" target="_top">Koyorinaにログイン</a>'
                          "してから、アプリを開き直してください。", 401)
        allowed = (previewable if kind == "preview" else viewable)(db, project, user)
        if allowed is None:
            return notice("アプリが見つかりません。", 404)
        login_id = login_sessions.current(request, db, user)
        token = login_sessions.issue_handoff(db, user.id, login_id, project, kind)
        db.commit()
    origin = origin_of(settings, project, kind)
    fragment = urlencode({"token": token, "next": app_hosts.safe_next(next, entrance(project, kind))})
    return RedirectResponse(f"{origin}{app_hosts.HANDOFF_PATH}#{fragment}", status_code=303, headers=NO_STORE)


@router.get(app_hosts.HANDOFF_PATH, include_in_schema=False)
def relay(request: Request):
    """フラグメントのトークンを、POSTの本文で送り直すだけのページ。"""
    settings = request.app.state.settings
    if placement(request) is None:
        raise HTTPException(404, "見つかりません。")
    nonce = secrets.token_urlsafe(16)
    path = app_hosts.HANDOFF_PATH
    body = ("<!doctype html><meta charset=\"utf-8\"><title>アプリ</title>"
            "<style>body{font-family:system-ui;margin:3rem;color:#33474c}</style>"
            f"<form id=\"handoff\" method=\"post\" action=\"{path}\">"
            "<input type=\"hidden\" name=\"token\"><input type=\"hidden\" name=\"next\">"
            "<noscript><p>アプリを開くにはJavaScriptを有効にしてください。</p></noscript></form>"
            f"<script nonce=\"{nonce}\">"
            "(function(){var p=new URLSearchParams(location.hash.slice(1));"
            "history.replaceState(null,'',location.pathname);"
            "var f=document.getElementById('handoff');"
            "f.elements.token.value=p.get('token')||'';f.elements.next.value=p.get('next')||'';"
            "f.submit();})();</script>")
    policy = (f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
              f"form-action 'self'; base-uri 'none'; frame-ancestors {settings.app_origin}")
    # このページのフォーム送信には、Originヘッダーが要る（receiveで確かめる）。no-referrer にすると
    # ブラウザは送信時の Origin を "null" にするので、同じオリジンにだけ伝える same-origin にする。
    # URLのフラグメント（トークン）は、リファラーにもOriginにも含まれない。
    headers = {**NO_STORE, "Referrer-Policy": "same-origin",
               "Content-Security-Policy": policy, "X-Content-Type-Options": "nosniff"}
    return Response(body, media_type="text/html; charset=utf-8", headers=headers)


@router.post(app_hosts.HANDOFF_PATH, include_in_schema=False)
async def receive(request: Request):
    settings = request.app.state.settings
    where = placement(request)
    if where is None:
        raise HTTPException(404, "見つかりません。")
    project_id, kind = where
    # 他のサイトから自分のトークンを送りつけ、別人としてログインさせる（ログインCSRF）のを防ぐ。
    if request.headers.get("origin") != origin_of(settings, project_id, kind):
        return notice(FAILED, 403)
    raw = await request.body()
    if len(raw) > MAX_BODY:
        return notice(FAILED, 413)
    form = parse_qs(raw.decode("utf-8", "replace"), max_num_fields=4)
    token = (form.get("token") or [""])[0]
    next = (form.get("next") or [""])[0]

    def take():
        with request.app.state.sessions() as db:
            found = login_sessions.consume_handoff(db, token, project_id, kind)
            db.commit()
            if found is None:
                return None
            user = db.get(User, found[0])
            return found if user is not None and user.enabled else None
    found = await run_in_threadpool(take)
    if found is None:
        return notice(FAILED, 401)
    user_id, login_id = found
    response = RedirectResponse(app_hosts.safe_next(next, entrance(project_id, kind)), status_code=303,
                                headers=NO_STORE)
    response.set_cookie(cookie_name(settings),
                        app_hosts.sign(settings.app_session_secret, "session", user_id, project_id, kind, login_id),
                        max_age=app_hosts.SESSION_MAX_AGE, path="/", httponly=True,
                        secure=settings.app_origin.startswith("https://"), samesite="lax")
    return response
