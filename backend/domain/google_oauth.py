"""Googleとの OAuth のやり取り（同意・トークン交換・失効）。仕様は docs/google-drive-broker.md §6.1・§8。

Koyorina本体だけがGoogleのトークンを持つ。ここはHTTPの呼び出しとURLの組み立てだけで、
DBやセッションには触れない（保存は api/google_oauth.py と core/google_grants.py）。
"""
from __future__ import annotations

import base64
import hashlib
import secrets
from urllib.parse import urlencode

import httpx

from backend.domain import google_drive

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
ABOUT_URL = "https://www.googleapis.com/drive/v3/about"
TIMEOUT = 15.0
# 同意で付くことを許す範囲。drive.file は必須で、これ以外のDriveの権限は受け取らない。
# openid / email / profile は、Googleがプロジェクトの基本スコープとして足すことがある。
ALLOWED_EXTRA = frozenset({"openid", "email", "profile",
                           "https://www.googleapis.com/auth/userinfo.email",
                           "https://www.googleapis.com/auth/userinfo.profile"})


class GoogleError(RuntimeError):
    """Googleとの通信の失敗。メッセージに応答の本文は入れない（トークンを含みうる）。"""


class NeedsConsent(GoogleError):
    """リフレッシュトークンが使えない。利用者に同意し直してもらう。"""


def new_pkce() -> tuple[str, str]:
    """(code_verifier, code_challenge)。S256。"""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).decode().rstrip("=")


def authorization_url(client: google_drive.Client, redirect_uri: str, state: str, challenge: str) -> str:
    query = {"client_id": client.client_id, "redirect_uri": redirect_uri, "response_type": "code",
             "scope": google_drive.SCOPE, "state": state, "code_challenge": challenge,
             "code_challenge_method": "S256", "access_type": "offline", "prompt": "consent",
             "include_granted_scopes": "false"}
    return f"{AUTH_URL}?{urlencode(query)}"


def scope_problem(granted: str) -> str | None:
    """付与されたスコープが想定どおりか。問題があれば利用者へ見せる理由を返す。"""
    scopes = set(granted.split())
    if google_drive.SCOPE not in scopes:
        return "Googleドライブへのアクセスが許可されませんでした。もう一度やり直し、許可にチェックを入れてください。"
    if scopes - ALLOWED_EXTRA - {google_drive.SCOPE}:
        return "想定外の権限が付与されたため、連携を完了できませんでした。"
    return None


def _post(url: str, data: dict) -> httpx.Response:
    return httpx.post(url, data=data, timeout=TIMEOUT)


def _get(url: str, token: str, params: dict) -> httpx.Response:
    return httpx.get(url, params=params, headers={"Authorization": f"Bearer {token}"}, timeout=TIMEOUT)


def open_stream(url: str, token: str, params: dict):
    """(応答, 閉じる関数)。本文はまだ読んでいない。呼び出し側が読み終えたら閉じる。"""
    client = httpx.Client(timeout=httpx.Timeout(30.0, read=60.0))
    try:
        response = client.send(client.build_request("GET", url, params=params,
                                                    headers={"Authorization": f"Bearer {token}"}), stream=True)
    except httpx.HTTPError:
        client.close()
        raise GoogleError("Googleに接続できませんでした。") from None

    def close():
        response.close()
        client.close()
    return response, close


def exchange_code(client: google_drive.Client, redirect_uri: str, code: str, verifier: str) -> dict:
    """認可コードをトークンへ交換する。{access_token, refresh_token, scope, expires_in} を返す。"""
    try:
        response = _post(TOKEN_URL, {"grant_type": "authorization_code", "code": code,
                                     "redirect_uri": redirect_uri, "client_id": client.client_id,
                                     "client_secret": client.client_secret, "code_verifier": verifier})
    except httpx.HTTPError:
        raise GoogleError("Googleに接続できませんでした。しばらくしてからやり直してください。") from None
    if response.status_code != 200:
        raise GoogleError("Googleが同意の確認を受け付けませんでした。もう一度やり直してください。")
    return response.json()


def refresh_access_token(client: google_drive.Client, refresh_token: str) -> tuple[str, int]:
    """(アクセストークン, 有効秒数)。取り消された・無効なら NeedsConsent。"""
    try:
        response = _post(TOKEN_URL, {"grant_type": "refresh_token", "refresh_token": refresh_token,
                                     "client_id": client.client_id, "client_secret": client.client_secret})
    except httpx.HTTPError:
        raise GoogleError("Googleに接続できませんでした。") from None
    if response.status_code == 400 and response.json().get("error") == "invalid_grant":
        raise NeedsConsent("Googleドライブの連携が取り消されています。もう一度同意してください。")
    if response.status_code != 200:
        raise GoogleError("Googleのアクセストークンを取得できませんでした。")
    body = response.json()
    return body["access_token"], int(body.get("expires_in", 3600))


def revoke(token: str) -> bool:
    """Google側でトークンを失効させる。失敗しても呼び出し側は先へ進む（再試行は呼び出し側）。"""
    try:
        return _post(REVOKE_URL, {"token": token}).status_code == 200
    except httpx.HTTPError:
        return False


def account_id(access_token: str) -> str | None:
    """Googleアカウントの識別子（permissionId）。取れなくても連携は成り立つ。"""
    try:
        response = _get(ABOUT_URL, access_token, {"fields": "user(permissionId)"})
        return str(response.json()["user"]["permissionId"])[:64] if response.status_code == 200 else None
    except (httpx.HTTPError, KeyError, ValueError):
        return None
