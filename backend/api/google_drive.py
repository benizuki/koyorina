"""Googleドライブ連携の設定。システム管理者は共通のクライアントを、テナント管理者は有効/無効と専用のクライアントを扱う。

仕様は docs/google-drive-broker.md。シークレットは暗号化して保存し、画面へは返さない。
同意・Picker・ファイル取得はここでは扱わない（別のルーター）。
"""
from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from backend.api.masters import existing_tenant, tenant_administrator
from backend.api.system_settings import administrator, secret_key
from backend.core.db import Audit, SystemSetting, TenantGoogleDriveSetting
from backend.domain import google_drive

router = APIRouter()


@router.get("/api/system/google-drive")
def system_get(request: Request):
    settings = request.app.state.settings
    with request.app.state.sessions() as db:
        administrator(request, db)
        row = db.get(SystemSetting, google_drive.KEY)
        return google_drive.visible(row.value if row else None, settings.app_origin, secret_key(settings))


@router.put("/api/system/google-drive")
async def system_update(payload: google_drive.SystemGoogleDriveInput, request: Request):
    settings = request.app.state.settings

    def save():
        with request.app.state.sessions() as db:
            admin = administrator(request, db)
            row = db.get(SystemSetting, google_drive.KEY) or SystemSetting(key=google_drive.KEY)
            try:
                row.value = google_drive.apply(row.value, payload, secret_key(settings))
            except google_drive.GoogleDriveError as exc:
                raise HTTPException(422, str(exc)) from None
            db.add(row)
            # 値は監査に残さない。有効にしたかどうかだけでよい。
            db.add(Audit(actor_id=admin.id, action="system.google_drive_updated", resource_id=google_drive.KEY,
                         detail=f"enabled={payload.enabled}"))
            db.commit()
            return google_drive.visible(row.value, settings.app_origin, secret_key(settings))
    return await run_in_threadpool(save)


def tenant_setting(db, tenant_id) -> dict:
    """このテナントの設定を、判定に使う辞書で返す（行が無ければ、すべて既定＝無効）。"""
    return google_drive.tenant_values(db.get(TenantGoogleDriveSetting, str(tenant_id)))


def system_value(db):
    row = db.get(SystemSetting, google_drive.KEY)
    return row.value if row else None


def platform_environment(request: Request, db, tenant_id) -> dict:
    """アプリの起動時に足す、Googleドライブ連携の環境変数（使えないテナントでは空）。"""
    return google_drive.environment(system_value(db), tenant_setting(db, tenant_id),
                                    request.app.state.settings.koyorina_internal_url)


@router.get("/api/tenants/{tenant_id}/google-drive")
def tenant_get(tenant_id: UUID, request: Request):
    settings = request.app.state.settings
    with request.app.state.sessions() as db:
        tenant_administrator(request, db, tenant_id)
        existing_tenant(db, tenant_id)
        return google_drive.tenant_visible(system_value(db), tenant_setting(db, tenant_id), settings.app_origin,
                                           secret_key(settings))


@router.put("/api/tenants/{tenant_id}/google-drive")
async def tenant_update(tenant_id: UUID, payload: google_drive.TenantGoogleDriveInput, request: Request):
    settings = request.app.state.settings

    def save():
        with request.app.state.sessions() as db:
            admin = tenant_administrator(request, db, tenant_id)
            existing_tenant(db, tenant_id)
            row = db.get(TenantGoogleDriveSetting, str(tenant_id)) or TenantGoogleDriveSetting(
                tenant_id=str(tenant_id))
            try:
                google_drive.apply_tenant(row, payload, secret_key(settings))
            except google_drive.GoogleDriveError as exc:
                raise HTTPException(422, str(exc)) from None
            if payload.enabled and not google_drive.available(system_value(db), google_drive.tenant_values(row)):
                raise HTTPException(409, "使えるOAuthクライアントがありません。このテナント専用のクライアントを入力するか、"
                                         "システム管理者に共通のクライアントの設定を依頼してください。")
            db.add(row)
            # 値は監査に残さない。有効か、専用のクライアントを使うかだけ。
            db.add(Audit(actor_id=admin.id, action="tenant.google_drive_updated", resource_id=str(tenant_id),
                         detail=f"enabled={payload.enabled}; own_client={payload.own_client}"))
            db.commit()
            return google_drive.tenant_visible(system_value(db), google_drive.tenant_values(row),
                                               settings.app_origin, secret_key(settings))
    return await run_in_threadpool(save)
