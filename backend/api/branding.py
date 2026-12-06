"""Public login artwork and its administrator-only settings."""
from base64 import b64decode, b64encode
from typing import Literal
from zlib import crc32

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from backend.api.system_settings import administrator
from backend.core.auth import get_db
from backend.core.db import Audit, SystemSetting, now
from backend.core.request_body import request_body

router = APIRouter(prefix="/api/system/login-art")
Artwork = Literal["light", "dark", "wordmark"]
KEYS = {"light": "login_art_light", "dark": "login_art_dark", "wordmark": "login_wordmark"}


def valid_png(data: bytes) -> bool:
    if not data.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR"):
        return False
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    if not (width and height and width * height <= 16_777_216):
        return False
    offset, has_pixels = 8, False
    view = memoryview(data)
    while offset + 12 <= len(data):
        size = int.from_bytes(data[offset:offset + 4], "big")
        kind = data[offset + 4:offset + 8]
        end = offset + 8 + size
        if end + 4 > len(data) or crc32(view[offset + 4:end]) != int.from_bytes(data[end:end + 4], "big"):
            return False
        if kind == b"IDAT" and size:
            has_pixels = True
        offset = end + 4
        if kind == b"IEND":
            return has_pixels and size == 0 and offset == len(data)
    return False


@router.get("")
def artwork_versions(db: Session = Depends(get_db)):
    rows = dict(db.execute(select(SystemSetting.key, SystemSetting.updated_at)
                           .where(SystemSetting.key.in_(KEYS.values()))).all())
    return {theme: rows[key].isoformat() for theme, key in KEYS.items() if key in rows}


@router.get("/{theme}")
def artwork(theme: Artwork, db: Session = Depends(get_db)):
    row = db.get(SystemSetting, KEYS[theme])
    if not row:
        raise HTTPException(404, "ログイン画像は未設定です。")
    return Response(b64decode(row.value["png"]), media_type="image/png")


@router.put("/{theme}", status_code=204)
async def save_artwork(theme: Artwork, request: Request, db: Session = Depends(get_db)):
    admin = administrator(request, db)
    data = await request_body(request, 5 * 1024 * 1024)
    if not valid_png(data):
        raise HTTPException(422, "有効なPNG画像（最大1,677万画素）を選択してください。")
    key = KEYS[theme]
    value = {"png": b64encode(data).decode("ascii")}
    db.execute(insert(SystemSetting).values(key=key, value=value).on_conflict_do_update(
        index_elements=[SystemSetting.key], set_={"value": value, "updated_at": now()}))
    db.add(Audit(actor_id=admin.id, action="system.login_art_updated", resource_id=key))
    db.commit()
    return Response(status_code=204)


@router.delete("/{theme}", status_code=204)
def reset_artwork(theme: Artwork, request: Request, db: Session = Depends(get_db)):
    admin = administrator(request, db)
    key = KEYS[theme]
    db.execute(delete(SystemSetting).where(SystemSetting.key == key))
    db.add(Audit(actor_id=admin.id, action="system.login_art_reset", resource_id=key))
    db.commit()
    return Response(status_code=204)
