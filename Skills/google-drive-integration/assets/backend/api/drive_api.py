"""Googleドライブ連携の画面向けAPI。core/koyorina_drive.py を呼ぶだけの薄いルーター。

`backend/main.py` で `app.include_router(drive_router)` する。
X-Forge-Auth の照合（APP_FORWARD_SECRET）は、このアプリの他のAPIと同じく、先に済んでいること。
業務の処理（CSVを読んで集計する、など）は、この層ではなく domain 層に書く。
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from backend.core.koyorina_drive import GRANT_HEADER, DriveClient, DriveError

router = APIRouter(prefix="/api/drive")


def drive(request: Request) -> DriveClient:
    """この要求の利用者に結びついたクライアント。Koyorina が付けた委任をそのまま使う。"""
    return DriveClient(request.headers.get(GRANT_HEADER))


def failure(error: DriveError) -> JSONResponse:
    """画面へ返す形。needs_consent が true なら、画面は「接続」を促す。理由にファイル名や内容は入れない。"""
    return JSONResponse({"error": error.message, "needs_consent": error.needs_consent}, status_code=error.status)


class ReferenceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reference: str = Field(min_length=1, max_length=2000)  # 共有リンクまたはID


@router.get("/connection")
def connection(request: Request):
    try:
        return drive(request).connection()
    except DriveError as error:
        return failure(error)


@router.get("/selections")
def selections(request: Request):
    try:
        return {"selections": drive(request).selections()}
    except DriveError as error:
        return failure(error)


@router.post("/selections")
def request_selection(payload: ReferenceInput, request: Request):
    """Koyorina の確認画面のURL。画面がポップアップで開き、利用者が許可すると指定が成立する。"""
    try:
        return {"confirm_url": drive(request).request_selection(payload.reference)}
    except DriveError as error:
        return failure(error)


@router.delete("/selections/{selection_id}")
def delete_selection(selection_id: str, request: Request):
    try:
        drive(request).delete_selection(selection_id)
        return {"deleted": True}
    except DriveError as error:
        return failure(error)


@router.get("/selections/{selection_id}/children")
def children(selection_id: str, request: Request, ref: str = "", page_token: str = ""):
    try:
        return drive(request).children(selection_id, ref, page_token)
    except DriveError as error:
        return failure(error)
