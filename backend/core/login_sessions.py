"""本体のログイン1回分と、生成アプリ側ホストへの一時的な引き渡し。

本体のセッションCookieは署名付きでサーバー側に状態を持たないため、ログアウトしても
生成アプリ側のCookie（別ホスト）は消せない。そこでログインごとにIDを発行してDBに置き、
生成アプリ側のCookieにそのIDを含める。本体でログアウトするとIDを取り消し、生成アプリ側の
Cookieも次の要求から効かなくなる。

引き渡しのトークンはURLのクエリに載せない（ロードバランサーのログに残る）。フラグメントで
渡し、生成アプリ側のページがPOSTの本文で送り直す。トークンはDBに1件ずつ記録し、使えば消す。
"""
import hashlib
import secrets
from datetime import timedelta
from sqlalchemy import delete, select
from backend.core.db import AppHandoff, LoginSession, now
from backend.domain import app_hosts

SESSION_KEY = "sid"
# 本体のセッションは操作のたびに延びるので、IDの記録は長めに残す。これより古いものは片付ける。
RETENTION = timedelta(days=30)


def start(db, user_id: str) -> str:
    """ログインに成功したときに呼ぶ。呼び出し側でコミットする。"""
    db.execute(delete(LoginSession).where(LoginSession.created_at < now() - RETENTION))
    login_id = secrets.token_urlsafe(32)
    db.add(LoginSession(id=login_id, user_id=str(user_id)))
    return login_id


def current(request, db, user) -> str:
    """今の本体セッションのログインID。この仕組みより前にログインしたセッションには、ここで発行する。"""
    login_id = request.session.get(SESSION_KEY)
    if isinstance(login_id, str) and active(db, login_id, user.id):
        return login_id
    login_id = start(db, user.id)
    db.flush()
    request.session[SESSION_KEY] = login_id
    return login_id


def active(db, login_id: str | None, user_id: str) -> bool:
    if not login_id:
        return False
    row = db.get(LoginSession, login_id)
    return row is not None and row.revoked_at is None and row.user_id == str(user_id)


def revoke(db, login_id) -> None:
    """本体のログアウト。生成アプリ側のCookieと、使われていない引き渡しも無効にする。"""
    if not isinstance(login_id, str):
        return
    row = db.get(LoginSession, login_id)
    if row is not None and row.revoked_at is None:
        row.revoked_at = now()
    db.execute(delete(AppHandoff).where(AppHandoff.login_session_id == login_id))


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_handoff(db, user_id: str, login_id: str, project_id, kind: str) -> str:
    """生成アプリ側ホストへ渡す一時トークン。呼び出し側でコミットする。"""
    db.execute(delete(AppHandoff).where(AppHandoff.expires_at < now()))
    token = secrets.token_urlsafe(32)
    db.add(AppHandoff(id=_digest(token), user_id=str(user_id), login_session_id=login_id,
                      project_id=str(project_id), kind=kind,
                      expires_at=now() + timedelta(seconds=app_hosts.HANDOFF_MAX_AGE)))
    return token


def consume_handoff(db, token: str, project_id, kind: str):
    """トークンを使い切る。期限・対象・ログインが有効なら (利用者ID, ログインID) を返す。

    行ロックを取ってから消すので、同じトークンを同時に送っても通るのは1回だけ。
    呼び出し側でコミットする。
    """
    if not isinstance(token, str) or not token or len(token) > 200:
        return None
    row = db.scalar(select(AppHandoff).where(AppHandoff.id == _digest(token)).with_for_update())
    if row is None:
        return None
    db.delete(row)
    db.flush()
    expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=now().tzinfo)
    if (expires < now() or row.project_id != str(project_id) or row.kind != kind
            or not active(db, row.login_session_id, row.user_id)):
        return None
    return row.user_id, row.login_session_id
