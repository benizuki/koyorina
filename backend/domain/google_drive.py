"""生成アプリが使うGoogleドライブ連携の設定。仕様は docs/google-drive-broker.md。

利用者OAuthの仲介はKoyorina本体が行い、アプリはGoogleのトークンを見ない。
ここで扱うのは、仲介に使うOAuthクライアントの設定と、テナントごとの有効/無効だけ。

  システム共通 … SystemSetting（キー google_drive）。既定のクライアント。シークレットは暗号化して持つ。
  テナント     … tenant_google_drive_settings。このテナントのアプリで使えるか。
                 テナント自身のクライアント（own_client）を持てる。

スコープは drive.readonly（制限付き）。外部公開の共通クライアントは、Googleの審査とセキュリティ評価が要る。
複数の組織が使うときは、各組織が自分のGCPプロジェクトで「内部」の同意画面のクライアントを作り、
テナントに登録する（審査が要らない）。クライアントは テナント自身 → システム共通 の順で引く。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.core import secret_box

KEY = "google_drive"
# 同意で求めるスコープ。読み取りだけ。利用者が読めるDrive全体に届くため、アプリへは
# 利用者が指定したファイル・フォルダ（とその配下）だけを、ブローカーが仲介する。
SCOPE = "https://www.googleapis.com/auth/drive.readonly"
CALLBACK_PATH = "/api/google/oauth/callback"

CLIENT_ID = r"^[0-9]{6,20}-[a-z0-9]{8,64}\.apps\.googleusercontent\.com$"
PROJECT_NUMBER = r"^[0-9]{6,20}$"
API_KEY = r"^[A-Za-z0-9_-]{20,100}$"
SECRET = r"^\S{8,200}$"
INTERNAL_URL = "KOYORINA_INTERNAL_URL"


class GoogleDriveError(ValueError):
    """画面へそのまま出せる日本語の理由を持つ。"""


def _check_optional(api_key: str, project_number: str) -> None:
    """Pickerを使うときだけ要る値。入れるなら、形を確かめる。"""
    if api_key and not re.fullmatch(API_KEY, api_key):
        raise GoogleDriveError("Picker用のAPIキーの形式が正しくありません。")
    if project_number and not re.fullmatch(PROJECT_NUMBER, project_number):
        raise GoogleDriveError("GCPプロジェクト番号の形式が正しくありません。")


class SystemGoogleDriveInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    enabled: bool = False
    client_id: str = Field(default="", max_length=120)
    # None は「変えない」。秘密は画面へ返していないので、送られてこなければ前の値を残す。
    client_secret: str | None = Field(default=None, max_length=200)
    # 任意。Pickerを使うときだけ。入れる場合、キーは画面へ渡る値なので、Googleのコンソールで制限しておく。
    picker_api_key: str = Field(default="", max_length=120)
    project_number: str = Field(default="", max_length=20)

    @model_validator(mode="after")
    def complete(self):
        if self.client_secret is not None and not re.fullmatch(SECRET, self.client_secret):
            raise GoogleDriveError("クライアントシークレットの形式が正しくありません。")
        _check_optional(self.picker_api_key, self.project_number)
        if self.client_id and not re.fullmatch(CLIENT_ID, self.client_id):
            raise GoogleDriveError("OAuthクライアントIDの形式が正しくありません（…apps.googleusercontent.com）。")
        if self.enabled and not self.client_id:
            raise GoogleDriveError("OAuthクライアントIDを入力してください。")
        return self


class TenantGoogleDriveInput(BaseModel):
    """テナント管理者が保存するもの。own_client を true にすると、テナント自身のクライアントを使う。"""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    enabled: bool
    own_client: bool = False
    client_id: str = Field(default="", max_length=120)
    client_secret: str | None = Field(default=None, max_length=200)
    picker_api_key: str = Field(default="", max_length=120)
    project_number: str = Field(default="", max_length=20)

    @model_validator(mode="after")
    def complete(self):
        if self.client_secret is not None and not re.fullmatch(SECRET, self.client_secret):
            raise GoogleDriveError("クライアントシークレットの形式が正しくありません。")
        _check_optional(self.picker_api_key, self.project_number)
        if self.client_id and not re.fullmatch(CLIENT_ID, self.client_id):
            raise GoogleDriveError("OAuthクライアントIDの形式が正しくありません（…apps.googleusercontent.com）。")
        if self.own_client and not self.client_id:
            raise GoogleDriveError("このテナント専用のOAuthクライアントIDを入力してください。")
        return self


DEFAULTS = {"enabled": False, "client_id": "", "picker_api_key": "", "project_number": ""}


def stored(value: dict | None) -> dict:
    """保存済みの値を、欠けた項目を補った形で返す。"""
    return {**DEFAULTS, "client_secret_encrypted": None,
            **{k: v for k, v in (value or {}).items() if k in DEFAULTS or k == "client_secret_encrypted"}}


def _seal(secret_key: str, plain: str) -> str:
    try:
        return secret_box.seal(secret_key, plain)
    except secret_box.SecretBoxUnavailable as exc:
        raise GoogleDriveError("シークレットを暗号化する鍵（TENANT_SECRET_KEY）が設定されていないため、"
                               "保存できません。運用担当者に設定を依頼してください。") from exc


def apply(previous: dict | None, payload: SystemGoogleDriveInput, secret_key: str) -> dict:
    """システム共通の値を作る。シークレットは暗号化する。クライアントIDを替えたら、前のシークレットは使わない。"""
    before = stored(previous)
    value = {**payload.model_dump(exclude={"client_secret"}),
             "client_secret_encrypted": before["client_secret_encrypted"]}
    if payload.client_id != before["client_id"]:
        value["client_secret_encrypted"] = None  # 別のクライアントのシークレットを引き継がない
    if payload.client_secret is not None:
        value["client_secret_encrypted"] = _seal(secret_key, payload.client_secret)
    if payload.enabled and not value["client_secret_encrypted"]:
        raise GoogleDriveError("クライアントシークレットを入力してください。")
    return value


# ---- テナント -------------------------------------------------------------------------------

def tenant_values(row) -> dict:
    """DBの行（無ければ None）を、判定に使う辞書にする。"""
    return {"enabled": bool(getattr(row, "enabled", False)), "own_client": bool(getattr(row, "own_client", False)),
            "client_id": getattr(row, "client_id", "") or "",
            "client_secret_encrypted": getattr(row, "client_secret_encrypted", None),
            "picker_api_key": getattr(row, "picker_api_key", "") or "",
            "project_number": getattr(row, "project_number", "") or ""}


def apply_tenant(row, payload: TenantGoogleDriveInput, secret_key: str) -> None:
    """テナントの行へ反映する。自分のクライアントを使わなくなったら、持っていた値は消す。"""
    before = tenant_values(row)
    row.enabled, row.own_client = payload.enabled, payload.own_client
    if not payload.own_client:
        row.client_id, row.client_secret_encrypted = "", None
        row.picker_api_key, row.project_number = "", ""
        return
    row.client_id = payload.client_id
    row.picker_api_key, row.project_number = payload.picker_api_key, payload.project_number
    secret = before["client_secret_encrypted"] if payload.client_id == before["client_id"] else None
    if payload.client_secret is not None:
        secret = _seal(secret_key, payload.client_secret)
    if not secret:
        raise GoogleDriveError("このテナント専用のクライアントシークレットを入力してください。")
    row.client_secret_encrypted = secret


def callback_url(app_origin: str) -> str:
    """Googleのクライアントに登録するリダイレクトURI。Koyorina本体のものが1つだけ（全テナント共通）。"""
    return app_origin.rstrip("/") + CALLBACK_PATH


def visible(value: dict | None, app_origin: str, secret_key: str) -> dict:
    """システム管理者へ返す形。シークレットは値を出さず、設定済みかどうかだけ伝える。"""
    current = stored(value)
    return {**{k: v for k, v in current.items() if k != "client_secret_encrypted"},
            "client_secret_configured": bool(current["client_secret_encrypted"]),
            "secrets_available": secret_box.available(secret_key),
            "redirect_uri": callback_url(app_origin), "scope": SCOPE}


def system_ready(system_value: dict | None) -> bool:
    current = stored(system_value)
    return bool(current["enabled"] and current["client_id"] and current["client_secret_encrypted"])


def own_client_ready(tenant: dict | None) -> bool:
    return bool(tenant and tenant.get("own_client") and tenant.get("client_id")
                and tenant.get("client_secret_encrypted"))


def available(system_value: dict | None, tenant: dict | None) -> bool:
    """このテナントのアプリでDrive連携を使えるか。仕様JSONの google_drive.available の元。

    テナントで有効にしたうえで、テナント自身のクライアント、またはシステム共通のクライアントが使えること。
    """
    return bool(tenant and tenant.get("enabled") and (own_client_ready(tenant) or system_ready(system_value)))


def tenant_visible(system_value: dict | None, tenant: dict | None, app_origin: str, secret_key: str) -> dict:
    """テナント管理者へ返す形。組織の管理者に許可してもらうための、実際に使うクライアントIDも添える。"""
    values = tenant_values(None) | (tenant or {})
    own, system = own_client_ready(values), system_ready(system_value)
    effective = values["client_id"] if own else (stored(system_value)["client_id"] if system else "")
    return {"enabled": values["enabled"], "own_client": values["own_client"], "client_id": values["client_id"],
            "client_secret_configured": bool(values["client_secret_encrypted"]),
            "picker_api_key": values["picker_api_key"], "project_number": values["project_number"],
            "system_enabled": system, "available": available(system_value, values),
            "effective_client_id": effective,
            "secrets_available": secret_box.available(secret_key),
            "redirect_uri": callback_url(app_origin), "scope": SCOPE}


@dataclass(frozen=True)
class Client:
    client_id: str
    client_secret: str
    picker_api_key: str
    project_number: str


def resolve_client(system_value: dict | None, tenant: dict | None, secret_key: str) -> Client | None:
    """同意とPickerに使うOAuthクライアント。使えないときは None。テナント自身 → システム共通の順。"""
    if not available(system_value, tenant):
        return None
    source = tenant if own_client_ready(tenant) else stored(system_value)
    try:
        secret = secret_box.open_(secret_key, source["client_secret_encrypted"])
    except secret_box.SecretBoxUnavailable:
        # 開けないシークレットは使わない。連携だけが止まる。
        return None
    return Client(source["client_id"], secret, source["picker_api_key"], source["project_number"])


def environment(system_value: dict | None, tenant: dict | None, internal_url: str) -> dict:
    """生成アプリへ渡す環境変数。連携を使えるテナントで、内部URLが設定されているときだけ。

    アプリは Googleのトークンを持たず、このURLのブローカーへ（委任ヘッダーを添えて）頼む。
    プラットフォームが決める値なので、アプリ側の環境変数では上書きさせない（preview_env.RESERVED）。
    """
    if not internal_url or not available(system_value, tenant):
        return {}
    return {INTERNAL_URL: internal_url.rstrip("/")}
