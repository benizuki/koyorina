"""Googleドライブの選択（Picker）をKoyorinaのオリジンで出すポップアップ。仕様は docs/google-drive-broker.md §6.2。

アクセストークンはこのページ（Koyorinaのオリジン）にしか渡らず、アプリのオリジンへは渡らない。
結果はアプリへ postMessage で返すが、宛先はトークンに結びつけたアプリのオリジン1つだけ。
返すのは選択のid・名前・種類だけで、DriveのファイルIDは返さない。
"""
from __future__ import annotations

import re
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from backend.api.google_oauth import client_for
from backend.api.system_settings import secret_key
from backend.core import drive_files, drive_selections, google_grants
from backend.core.auth import actor
from backend.core.db import Audit, Project
from backend.domain import drive_delegation, google_oauth

router = APIRouter(prefix="/api/google")
FILE_ID = r"^[A-Za-z0-9_-]{10,100}$"
FILE_URL = "https://www.googleapis.com/drive/v3/files/"

PAGE = """<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><title>Googleドライブから選ぶ</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{font:15px/1.7 system-ui,sans-serif;margin:0;display:grid;place-items:center;min-height:100vh;color:#333}
main{max-width:28rem;padding:2rem;text-align:center}</style></head>
<body><main><p id="msg" role="status">Googleドライブを開いています…</p></main>
<script src="/api/google/picker.js"></script></body></html>"""

SCRIPT = r"""(async () => {
  const token = new URLSearchParams(location.search).get('token') || '';
  const say = (text) => { document.getElementById('msg').textContent = text; };
  const send = (payload, origin) => { if (window.opener && origin) window.opener.postMessage(payload, origin); };
  let ctx;
  try {
    const response = await fetch('/api/google/picker/context?token=' + encodeURIComponent(token));
    ctx = await response.json();
    if (!response.ok) throw new Error(ctx.error || '');
  } catch (e) { say(e.message || 'Googleドライブを開けませんでした。最初からやり直してください。'); return; }
  await new Promise((resolve, reject) => {
    const tag = document.createElement('script'); tag.src = 'https://apis.google.com/js/api.js';
    tag.onload = resolve; tag.onerror = reject; document.head.appendChild(tag);
  }).catch(() => say('Googleの画面を読み込めませんでした。通信を確認してください。'));
  if (!window.gapi) return;
  await new Promise((resolve) => gapi.load('picker', resolve));
  const view = (configure) => configure(new google.picker.DocsView(google.picker.ViewId.DOCS)
    .setIncludeFolders(true).setSelectFolderEnabled(true));
  const finish = async (data) => {
    if (data.action === google.picker.Action.CANCEL) {
      send({ type: 'koyorina.drive.cancelled' }, ctx.origin); window.close(); return;
    }
    if (data.action !== google.picker.Action.PICKED) return;
    say('選択を保存しています…');
    const response = await fetch('/api/google/picker/selections', { method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token, ids: data.docs.map((doc) => doc.id) }) });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) { say(result.error || '選択を保存できませんでした。'); return; }
    send({ type: 'koyorina.drive.selected', selections: result.selections }, ctx.origin);
    window.close();
  };
  const builder = new google.picker.PickerBuilder()
    .addView(view((v) => v)).addView(view((v) => v.setOwnedByMe(false))).addView(view((v) => v.setEnableDrives(true)))
    .setOAuthToken(ctx.access_token)
    .enableFeature(google.picker.Feature.MULTISELECT_ENABLED).enableFeature(google.picker.Feature.SUPPORT_DRIVES)
    .setCallback(finish);
  // APIキーとプロジェクト番号は任意（設定されているときだけ渡す）。
  if (ctx.api_key) builder.setDeveloperKey(ctx.api_key);
  if (ctx.app_id) builder.setAppId(ctx.app_id);
  builder.build().setVisible(true);
  say('');
})();
"""


MAX_ACTIVE_SELECTIONS = 200


def verified(request: Request, db, token: str, read=drive_delegation.read_picker):
    """トークン・ログイン中の利用者・プロジェクトが揃って合うときだけ通す。"""
    settings = request.app.state.settings
    data = read(settings.app_session_secret, token)
    if data is None:
        raise HTTPException(400, "このリンクは無効か、期限が切れています。アプリから開き直してください。")
    user = actor(request, db)
    if user.id != data["u"]:
        raise HTTPException(403, "このリンクは、開いた本人のものではありません。")
    project = db.get(Project, data["p"])
    if project is None:
        raise HTTPException(404, "アプリが見つかりません。")
    return data, user, project


@router.get("/picker")
def page(request: Request, token: str = ""):
    with request.app.state.sessions() as db:
        data, user, project = verified(request, db, token)
        client = client_for(request, db, user, project.tenant_id)
        if not google_grants.status(db, user.id, client)["connected"]:
            # 同意がまだ（または取り消し）。同意のあと、このページへ戻る。
            back = f"/api/google/picker?token={quote(token)}"
            return RedirectResponse(f"/api/google/oauth/start?tenant_id={project.tenant_id}&return_to={quote(back)}",
                                    status_code=303)
    return HTMLResponse(PAGE)


CONNECT_PAGE = PAGE.replace("Googleドライブから選ぶ", "Googleドライブに接続").replace(
    "Googleドライブを開いています…", "接続を確かめています…").replace("/api/google/picker.js", "/api/google/connect.js")
CONNECT_SCRIPT = r"""(async () => {
  const token = new URLSearchParams(location.search).get('token') || '';
  const say = (text) => { document.getElementById('msg').textContent = text; };
  try {
    const response = await fetch('/api/google/connect/context?token=' + encodeURIComponent(token));
    const ctx = await response.json();
    if (!response.ok) throw new Error(ctx.error || '');
    if (window.opener) window.opener.postMessage({ type: 'koyorina.drive.connected' }, ctx.origin);
    say('接続しました。この画面を閉じます。');
    window.close();
  } catch (e) { say(e.message || '接続を確かめられませんでした。最初からやり直してください。'); }
})();
"""


@router.get("/connect")
def connect_page(request: Request, token: str = ""):
    """同意だけを行うポップアップ。同意がまだなら同意へ案内し、終わったらこのページへ戻る。"""
    with request.app.state.sessions() as db:
        data, user, project = verified(request, db, token)
        client = client_for(request, db, user, project.tenant_id)
        if not google_grants.status(db, user.id, client)["connected"]:
            back = f"/api/google/connect?token={quote(token)}"
            return RedirectResponse(f"/api/google/oauth/start?tenant_id={project.tenant_id}&return_to={quote(back)}",
                                    status_code=303)
    return HTMLResponse(CONNECT_PAGE)


@router.get("/connect.js")
def connect_script():
    return Response(CONNECT_SCRIPT, media_type="text/javascript")


@router.get("/connect/context")
async def connect_context(request: Request, token: str = ""):
    """同意済みであることを確かめ、結果を返す宛先（アプリのオリジン）を渡す。トークンは渡さない。"""
    def run():
        with request.app.state.sessions() as db:
            data, user, project = verified(request, db, token)
            client = client_for(request, db, user, project.tenant_id)
            if not google_grants.status(db, user.id, client)["connected"]:
                raise HTTPException(409, "Googleドライブ連携が完了していません。")
            return {"origin": data["o"]}
    return await run_in_threadpool(run)


CONFIRM_PAGE = """<!doctype html>
<html lang="ja"><head><meta charset="utf-8"><title>読み取りの確認</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>body{font:15px/1.7 system-ui,sans-serif;margin:0;display:grid;place-items:center;min-height:100vh;color:#333}
main{max-width:30rem;padding:2rem}h1{font-size:1.15rem}dt{color:#666;font-size:.85rem}dd{margin:0 0 .8rem;overflow-wrap:anywhere}
button{font:inherit;padding:.5rem 1.1rem;margin-right:.6rem}</style></head>
<body><main><h1>Googleドライブの読み取りを許可しますか</h1><p id="msg" role="status">確かめています…</p>
<div id="ask" hidden><dl><dt>アプリ</dt><dd id="app"></dd><dt id="kind"></dt><dd id="name"></dd></dl>
<p id="note"></p><button id="allow" type="button">許可する</button><button id="deny" type="button">やめる</button></div></main>
<script src="/api/google/confirm.js"></script></body></html>"""
CONFIRM_SCRIPT = r"""(async () => {
  const token = new URLSearchParams(location.search).get('token') || '';
  const el = (id) => document.getElementById(id);
  const say = (text) => { el('msg').textContent = text; };
  let ctx;
  try {
    const response = await fetch('/api/google/confirm/context?token=' + encodeURIComponent(token));
    ctx = await response.json();
    if (!response.ok) throw new Error(ctx.error || '');
  } catch (e) { say(e.message || '確かめられませんでした。最初からやり直してください。'); return; }
  const send = (payload) => { if (window.opener) window.opener.postMessage(payload, ctx.origin); };
  // 名前は利用者のDriveから来る値。必ず textContent で入れる。
  el('app').textContent = ctx.app_name; el('name').textContent = ctx.name;
  el('kind').textContent = ctx.is_folder ? 'フォルダ' : 'ファイル';
  el('note').textContent = (ctx.is_folder ? 'このフォルダの中のすべてのファイルとフォルダを、' : 'このファイルを、')
    + 'アプリが30日間読み取れるようになります。書き込みや共有の変更はできません。';
  say(''); el('ask').hidden = false;
  el('deny').onclick = () => { send({ type: 'koyorina.drive.cancelled' }); window.close(); };
  el('allow').onclick = async () => {
    el('allow').disabled = true; say('保存しています…');
    const response = await fetch('/api/google/confirm', { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token }) });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) { say(result.error || '保存できませんでした。'); el('allow').disabled = false; return; }
    send({ type: 'koyorina.drive.selected', selections: result.selections });
    say('許可しました。この画面を閉じます。'); el('ask').hidden = true; window.close();
  };
})();
"""


@router.get("/confirm")
def confirm_page(request: Request, token: str = ""):
    """アプリが頼んだ1つのファイル・フォルダを、利用者本人に確認してもらうポップアップ。"""
    with request.app.state.sessions() as db:
        _, user, project = verified(request, db, token, drive_delegation.read_confirm)
        client = client_for(request, db, user, project.tenant_id)
        if not google_grants.status(db, user.id, client)["connected"]:
            back = f"/api/google/confirm?token={quote(token)}"
            return RedirectResponse(f"/api/google/oauth/start?tenant_id={project.tenant_id}&return_to={quote(back)}",
                                    status_code=303)
    return HTMLResponse(CONFIRM_PAGE)


@router.get("/confirm.js")
def confirm_script():
    return Response(CONFIRM_SCRIPT, media_type="text/javascript")


def confirmable(request: Request, db, token: str):
    """利用者本人のトークンで開けることを確かめ、(データ, 利用者, プロジェクト, ファイルの情報) を返す。"""
    data, user, project = verified(request, db, token, drive_delegation.read_confirm)
    client = client_for(request, db, user, project.tenant_id)
    try:
        access = google_grants.access_token(db, user.id, client, secret_key(request.app.state.settings))
        info = drive_files.metadata(access, data["f"])
    except google_oauth.NeedsConsent as exc:
        raise HTTPException(409, str(exc)) from None
    except google_oauth.GoogleError as exc:
        raise HTTPException(502, str(exc)) from None
    except drive_files.DriveFileError as exc:
        message = ("このファイルまたはフォルダを、あなたのGoogleアカウントで開けませんでした。"
                   "リンクと、共有の設定を確認してください。") if exc.status == 404 else exc.message
        raise HTTPException(exc.status, message) from None
    if info.get("mimeType") == "application/vnd.google-apps.shortcut":
        raise HTTPException(422, "ショートカットは指定できません。元のファイルまたはフォルダのリンクを貼ってください。")
    return data, user, project, info


@router.get("/confirm/context")
async def confirm_context(request: Request, token: str = ""):
    def run():
        with request.app.state.sessions() as db:
            data, _, project, info = confirmable(request, db, token)
            return {"origin": data["o"], "app_name": project.name, "name": str(info.get("name", "")),
                    "is_folder": info.get("mimeType") == drive_selections.FOLDER}
    return await run_in_threadpool(run)


class ConfirmInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(max_length=2000)


@router.post("/confirm")
async def confirm(payload: ConfirmInput, request: Request):
    """利用者が「許可する」を押した。ここで初めて指定が成立する（Koyorina の画面からの要求だけが届く）。"""
    def run():
        with request.app.state.sessions() as db:
            data, user, project, info = confirmable(request, db, payload.token)
            current = drive_selections.active(db, user.id, project.id, data["k"])
            if len(current) >= MAX_ACTIVE_SELECTIONS and data["f"] not in {row.file_id for row in current}:
                raise HTTPException(422, "指定できる数の上限に達しました。不要なものを取り消してください。")
            rows = drive_selections.create(db, user.id, project.id, data["k"],
                                           [{"id": info["id"], "name": str(info.get("name", "")),
                                             "mime_type": str(info.get("mimeType", ""))}])
            # ファイル名・IDは監査に残さない。
            db.add(Audit(actor_id=user.id, action="google_drive.selected", resource_id=project.id,
                         detail=f"count=1; kind={data['k']}; via=link"))
            db.commit()
            return [drive_selections.output(row) for row in rows]
    return {"selections": await run_in_threadpool(run)}


@router.get("/picker.js")
def script():
    return Response(SCRIPT, media_type="text/javascript")


@router.get("/picker/context")
async def context(request: Request, token: str = ""):
    settings = request.app.state.settings

    def run():
        with request.app.state.sessions() as db:
            data, user, project = verified(request, db, token)
            client = client_for(request, db, user, project.tenant_id)
            try:
                access = google_grants.access_token(db, user.id, client, secret_key(settings))
            except google_oauth.NeedsConsent as exc:
                raise HTTPException(409, str(exc)) from None
            except google_oauth.GoogleError as exc:
                raise HTTPException(502, str(exc)) from None
            return {"access_token": access, "api_key": client.picker_api_key,
                    "app_id": client.project_number, "origin": data["o"]}
    return await run_in_threadpool(run)


class PickedInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(max_length=2000)
    ids: list[str] = Field(min_length=1, max_length=drive_selections.MAX_PER_SELECTION)


@router.post("/picker/selections")
async def save_selections(payload: PickedInput, request: Request):
    """選ばれたIDをGoogleに照会して確かめ、名前と種類は照会結果を使う（画面から来た値を信じない）。"""
    settings = request.app.state.settings
    if any(not re.fullmatch(FILE_ID, item) for item in payload.ids):
        raise HTTPException(422, "選択の形式が正しくありません。")

    def run():
        with request.app.state.sessions() as db:
            data, user, project = verified(request, db, payload.token)
            client = client_for(request, db, user, project.tenant_id)
            try:
                access = google_grants.access_token(db, user.id, client, secret_key(settings))
            except google_oauth.NeedsConsent as exc:
                raise HTTPException(409, str(exc)) from None
            files = []
            for file_id in dict.fromkeys(payload.ids):
                try:
                    response = google_oauth._get(FILE_URL + file_id, access,
                                                 {"fields": "id,name,mimeType", "supportsAllDrives": "true"})
                except Exception:
                    raise HTTPException(502, "Googleに接続できませんでした。") from None
                if response.status_code != 200:
                    raise HTTPException(422, "選択したファイルを確認できませんでした。選び直してください。")
                body = response.json()
                files.append({"id": body["id"], "name": str(body.get("name", "")),
                              "mime_type": str(body.get("mimeType", ""))})
            rows = drive_selections.create(db, user.id, project.id, data["k"], files)
            # ファイル名・IDは監査に残さない。件数だけ。
            db.add(Audit(actor_id=user.id, action="google_drive.selected", resource_id=project.id,
                         detail=f"count={len(rows)}; kind={data['k']}"))
            db.commit()
            return [drive_selections.output(row) for row in rows]
    return {"selections": await run_in_threadpool(run)}
