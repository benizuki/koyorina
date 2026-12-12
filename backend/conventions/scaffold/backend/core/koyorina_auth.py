"""Koyorina が転送した本人情報を業務 API の依存関係として使う。"""
from dataclasses import dataclass
import hmac
import os
from uuid import UUID

from fastapi import HTTPException, Request


@dataclass(frozen=True)
class User:
    id: UUID
    email: str
    admin: bool


def current_user(request: Request) -> User:
    headers = request.headers
    secret = os.getenv("APP_FORWARD_SECRET", "")
    token = headers.get("X-Forge-Auth", "")
    if not secret or not hmac.compare_digest(secret.encode(), token.encode()):
        raise HTTPException(401, "認証が必要です。")
    try:
        user_id = UUID(headers.get("X-Forge-User-Id", ""))
    except ValueError:
        raise HTTPException(401, "利用者を確認できません。") from None
    email = headers.get("X-Forge-User-Email", "")
    if not email:
        raise HTTPException(401, "利用者を確認できません。")
    return User(user_id, email, headers.get("X-Forge-User-Admin") == "true")
