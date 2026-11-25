"""アプリのバックエンドがKoyorinaへ呼ぶ、Googleドライブの内部API。仕様は docs/google-drive-broker.md §7.1。

認証は Cookie ではなくヘッダーで行う（アプリは利用者のCookieを持たない）。
  X-Forge-Drive-Grant … Koyorinaが転送のたびに付ける署名付きの委任。いま要求している利用者・プロジェクトの分だけ
  X-Forge-Auth        … そのアプリの転送合言葉（従来と同じ）
どちらも合わなければ拒否する。利用者IDはアプリに申告させない。
"""
from __future__ import annotations

import hmac
from dataclasses import dataclass
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from backend.api.google_drive import system_value, tenant_setting
from backend.api.system_settings import secret_key
from backend.core import app_session, drive_files, drive_selections, google_grants
from backend.core.db import Audit, Project, User
from backend.domain import drive_delegation, drive_reference, google_drive, google_oauth
from backend.domain.preview import forward_secret
from backend.domain.publication import published_secret

router = APIRouter(prefix="/internal/google")


@dataclass(frozen=True)
class Delegation:
    user_id: str
    project_id: str
    kind: str
    tenant_id: str


def project_secret(settings, project_id, kind: str) -> str:
    if kind == "published":
        return published_secret(project_id, settings.app_session_secret)
    return forward_secret(project_id, settings.app_session_secret)


def delegated(request: Request, db, grant: str | None, auth: str | None) -> Delegation:
    """委任と合言葉を確かめ、いま許されている範囲を返す。"""
    settings = request.app.state.settings
    data = drive_delegation.read_grant(settings.app_session_secret, grant or "")
    if data is None:
        raise HTTPException(401, "認証できません。")
    expected = project_secret(settings, data["p"], data["k"])
    if not auth or not hmac.compare_digest(auth, expected):
        raise HTTPException(401, "認証できません。")
    project = db.get(Project, data["p"])
    user = db.get(User, data["u"])
    if project is None or user is None or not user.enabled:
        raise HTTPException(404, "対象が見つかりません。")
    if not google_drive.available(system_value(db), tenant_setting(db, project.tenant_id)):
        raise HTTPException(409, "このアプリのテナントではGoogleドライブ連携を使えません。管理者に依頼してください。")
    return Delegation(user.id, project.id, data["k"], project.tenant_id)


def authenticate(request: Request, grant, auth) -> Delegation:
    with request.app.state.sessions() as db:
        return delegated(request, db, grant, auth)


@router.post("/picker-sessions")
async def picker_session(request: Request, x_forge_drive_grant: str | None = Header(default=None),
                         x_forge_auth: str | None = Header(default=None)):
    """ポップアップで開くPickerのURL。同意がまだなら、Picker側が同意へ案内する。"""
    settings = request.app.state.settings
    who = await run_in_threadpool(authenticate, request, x_forge_drive_grant, x_forge_auth)
    origin = app_session.origin_of(settings, who.project_id, who.kind)
    token = drive_delegation.sign_picker(settings.app_session_secret, who.user_id, who.project_id, who.kind, origin)
    return {"picker_url": f"{settings.app_origin.rstrip('/')}/api/google/picker?token={token}",
            "expires_in": drive_delegation.PICKER_MAX_AGE}


@router.get("/selections")
async def selections(request: Request, x_forge_drive_grant: str | None = Header(default=None),
                     x_forge_auth: str | None = Header(default=None)):
    def run():
        with request.app.state.sessions() as db:
            who = delegated(request, db, x_forge_drive_grant, x_forge_auth)
            return [drive_selections.output(row)
                    for row in drive_selections.active(db, who.user_id, who.project_id, who.kind)]
    return {"selections": await run_in_threadpool(run)}


@router.delete("/selections/{selection_id}")
async def delete_selection(selection_id: UUID, request: Request,
                           x_forge_drive_grant: str | None = Header(default=None),
                           x_forge_auth: str | None = Header(default=None)):
    def run():
        with request.app.state.sessions() as db:
            who = delegated(request, db, x_forge_drive_grant, x_forge_auth)
            row = drive_selections.get_active(db, selection_id, who.user_id, who.project_id, who.kind)
            if row is None:
                raise HTTPException(404, "選択が見つかりません。")
            drive_selections.revoke(db, row)
            db.add(Audit(actor_id=who.user_id, action="google_drive.selection_revoked", resource_id=who.project_id))
            db.commit()
    await run_in_threadpool(run)
    return {"deleted": True}


def drive_token(request: Request, db, who: Delegation) -> str:
    """この利用者のアクセストークン。連携が切れていれば、選び直し（再同意）を求める。"""
    settings = request.app.state.settings
    client = google_drive.resolve_client(system_value(db), tenant_setting(db, who.tenant_id), secret_key(settings))
    if client is None:
        raise HTTPException(409, "このアプリのテナントではGoogleドライブ連携を使えません。管理者に依頼してください。")
    try:
        return google_grants.access_token(db, who.user_id, client, secret_key(settings))
    except google_oauth.NeedsConsent as exc:
        # アプリが「選び直してください」と案内できるよう、再同意が要ることを印で返す。
        raise HTTPException(409, str(exc), headers={"X-Koyorina-Needs-Consent": "true"}) from None
    except google_oauth.GoogleError as exc:
        raise HTTPException(502, str(exc)) from None


def target(request: Request, db, who: Delegation, selection_id, ref: str):
    """選択と、その中の対象（選択そのもの、または配下の参照）を解決する。"""
    row = drive_selections.get_active(db, selection_id, who.user_id, who.project_id, who.kind)
    if row is None:
        raise HTTPException(404, "選択が見つかりません。期限切れ、または取り消されています。選び直してください。")
    if not ref:
        return row, row.file_id, 0
    data = drive_delegation.read_ref(request.app.state.settings.app_session_secret, ref, row.id)
    if data is None:
        raise HTTPException(400, "参照が無効か、期限が切れています。一覧を取り直してください。")
    return row, data["f"], data["d"]


@router.get("/selections/{selection_id}/children")
async def selection_children(selection_id: UUID, request: Request, ref: str = "", page_token: str = "",
                             size: int = drive_files.MAX_PAGE,
                             x_forge_drive_grant: str | None = Header(default=None),
                             x_forge_auth: str | None = Header(default=None)):
    """フォルダ直下の一覧。ref を省くと選択したフォルダ、渡すとその配下のフォルダ。"""
    settings = request.app.state.settings

    def run():
        with request.app.state.sessions() as db:
            who = delegated(request, db, x_forge_drive_grant, x_forge_auth)
            row, file_id, depth = target(request, db, who, selection_id, ref)
            if not ref and not row.is_folder:
                raise HTTPException(422, "フォルダではありません。内容は /content で取得してください。")
            token = drive_token(request, db, who)
        try:
            return drive_files.listing(settings.app_session_secret, row.id, token, file_id, depth,
                                       page_token[:500], size)
        except drive_files.DriveFileError as exc:
            raise HTTPException(exc.status, exc.message) from None
    return await run_in_threadpool(run)


@router.get("/selections/{selection_id}/content")
async def selection_content(selection_id: UUID, request: Request, ref: str = "", format: str = "",
                            x_forge_drive_grant: str | None = Header(default=None),
                            x_forge_auth: str | None = Header(default=None)):
    """ファイルの内容。ref を省くと選択したファイル、渡すとフォルダ配下のファイル。"""
    def run():
        with request.app.state.sessions() as db:
            who = delegated(request, db, x_forge_drive_grant, x_forge_auth)
            row, file_id, _ = target(request, db, who, selection_id, ref)
            token = drive_token(request, db, who)
        # DBの接続は、転送が終わるまで持たない。
        try:
            info, url, params = drive_files.plan(token, file_id, format)
            drive_files.acquire(who.user_id)
        except drive_files.DriveFileError as exc:
            raise HTTPException(exc.status, exc.message) from None
        try:
            response, close = drive_files.open_content(token, url, params)
        except drive_files.DriveFileError as exc:
            drive_files.release(who.user_id)
            raise HTTPException(exc.status, exc.message) from None
        media = response.headers.get("content-type", "").split(";")[0] or "application/octet-stream"
        headers = {"Content-Disposition": drive_files.content_disposition(str(info.get("name", ""))),
                   "Cache-Control": "no-store"}
        if response.headers.get("content-length", "").isdigit():
            headers["Content-Length"] = response.headers["content-length"]
        return StreamingResponse(drive_files.stream(response, close, who.user_id), media_type=media,
                                 headers=headers)
    return await run_in_threadpool(run)


class ReferenceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reference: str = Field(min_length=1, max_length=2000)


@router.post("/selections")
async def request_selection(payload: ReferenceInput, request: Request,
                            x_forge_drive_grant: str | None = Header(default=None),
                            x_forge_auth: str | None = Header(default=None)):
    """共有リンクまたはIDの読み取りを、利用者に確認してもらうためのURLを返す。ここでは指定は成立しない。

    drive.readonly は利用者のDrive全体に届く。アプリのサーバーが知っているIDを黙って指定できると、
    利用者が選んでいないファイルまで読めてしまう。そこで、Koyorina の画面で本人が許可したものだけを
    指定にする。確認の前は、ファイルの有無も名前もアプリへ返さない（Googleへも問い合わせない）。
    """
    file_id = drive_reference.parse(payload.reference)
    if file_id is None:
        raise HTTPException(422, "Googleドライブの共有リンクまたはIDを入力してください。")
    settings = request.app.state.settings
    who = await run_in_threadpool(authenticate, request, x_forge_drive_grant, x_forge_auth)
    origin = app_session.origin_of(settings, who.project_id, who.kind)
    token = drive_delegation.sign_confirm(settings.app_session_secret, who.user_id, who.project_id, who.kind,
                                          origin, file_id)
    return {"confirm_url": f"{settings.app_origin.rstrip('/')}/api/google/confirm?token={token}",
            "expires_in": drive_delegation.PICKER_MAX_AGE}


@router.get("/connection")
async def connection(request: Request, x_forge_drive_grant: str | None = Header(default=None),
                     x_forge_auth: str | None = Header(default=None)):
    """利用者がGoogleドライブ連携に同意済みか。未同意なら、同意のポップアップを開くURLを返す。"""
    settings = request.app.state.settings

    def run():
        with request.app.state.sessions() as db:
            who = delegated(request, db, x_forge_drive_grant, x_forge_auth)
            client = google_drive.resolve_client(system_value(db), tenant_setting(db, who.tenant_id),
                                                 secret_key(settings))
            return who, bool(client and google_grants.status(db, who.user_id, client)["connected"])
    who, connected = await run_in_threadpool(run)
    origin = app_session.origin_of(settings, who.project_id, who.kind)
    token = drive_delegation.sign_picker(settings.app_session_secret, who.user_id, who.project_id, who.kind, origin)
    return {"connected": connected,
            "connect_url": f"{settings.app_origin.rstrip('/')}/api/google/connect?token={token}",
            "expires_in": drive_delegation.PICKER_MAX_AGE}
