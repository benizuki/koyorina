"""Koyorina の Google ドライブ連携（ブローカー）を呼ぶクライアント。

このアプリは Google の資格情報を一切持たない。Googleとのやり取り（同意・トークン・ファイルの取得）は
すべて Koyorina が行い、ここからは Koyorina の内部API（KOYORINA_INTERNAL_URL）へ頼むだけ。

呼ぶたびに2つのヘッダーを付ける。
  X-Forge-Drive-Grant … Koyorina がこの要求を転送するときに付けた、いま操作している利用者の委任。
                        受け取った値を、そのまま返す。保存しない・ログへ出さない。
  X-Forge-Auth        … APP_FORWARD_SECRET（Koyorina とこのアプリの合言葉）。
"""
from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

import httpx

GRANT_HEADER = "X-Forge-Drive-Grant"
MAX_READ_BYTES = 20 * 1024 * 1024  # read() で一度にメモリへ載せる上限。大きいものは stream() で処理する。


class DriveError(Exception):
    """利用者へそのまま見せてよい日本語の理由と、HTTPの状態を持つ。"""

    def __init__(self, status: int, message: str, needs_consent: bool = False):
        super().__init__(message)
        self.status, self.message, self.needs_consent = status, message, needs_consent


def _base() -> str:
    url = os.environ.get("KOYORINA_INTERNAL_URL", "").rstrip("/")
    if not url:
        # 連携が使えないテナント、または基盤が設定していない。アプリは起動したまま、この機能だけを止める。
        raise DriveError(503, "Googleドライブ連携がこのアプリでは有効になっていません。"
                              "管理者に、テナントでの有効化を依頼してください。")
    return url


def _raise(response: httpx.Response) -> None:
    if response.status_code < 400:
        return
    try:
        message = response.json().get("error") or ""
    except ValueError:
        message = ""
    raise DriveError(response.status_code, message or "Googleドライブの処理に失敗しました。",
                     needs_consent=response.headers.get("X-Koyorina-Needs-Consent") == "true")


class DriveClient:
    """1つの利用者の要求に結びついたクライアント。grant はその要求のヘッダーから取る。"""

    def __init__(self, grant: str | None, transport: httpx.BaseTransport | None = None):
        secret = os.environ.get("APP_FORWARD_SECRET", "")
        if not grant or not secret:
            raise DriveError(401, "ログインし直してください。")
        self._headers = {GRANT_HEADER: grant, "X-Forge-Auth": secret}
        self._transport = transport

    def _client(self) -> httpx.Client:
        return httpx.Client(base_url=_base(), headers=self._headers, transport=self._transport,
                            timeout=httpx.Timeout(30.0, read=120.0))

    def _call(self, method: str, path: str, **kwargs) -> dict:
        try:
            with self._client() as client:
                response = client.request(method, "/internal/google" + path, **kwargs)
        except httpx.HTTPError:
            raise DriveError(502, "Googleドライブ連携に接続できませんでした。しばらくしてからやり直してください。") from None
        _raise(response)
        return response.json()

    def connection(self) -> dict:
        """{connected, connect_url}。未同意なら、connect_url をポップアップで開いてもらう。"""
        return self._call("GET", "/connection")

    def selections(self) -> list[dict]:
        return self._call("GET", "/selections")["selections"]

    def picker_url(self) -> str:
        """ファイル選択ダイアログのURL。画面がポップアップで開き、利用者が選ぶと指定が成立する（標準の方法）。"""
        return self._call("POST", "/picker-sessions")["picker_url"]

    def request_selection(self, reference: str) -> str:
        """利用者が貼った共有リンクまたはIDについて、Koyorina の確認画面のURLを返す。

        ここでは指定は成立しない。画面がこのURLをポップアップで開き、利用者が「許可する」を押すと成立する。
        """
        return self._call("POST", "/selections", json={"reference": reference})["confirm_url"]

    def delete_selection(self, selection_id: str) -> None:
        self._call("DELETE", f"/selections/{selection_id}")

    def children(self, selection_id: str, ref: str = "", page_token: str = "") -> dict:
        """フォルダ直下。{items: [{ref, name, mime_type, is_folder, size}], next_page_token}。
        ref を省くと指定したフォルダ、渡すとその配下のフォルダ。"""
        params = {key: value for key, value in (("ref", ref), ("page_token", page_token)) if value}
        return self._call("GET", f"/selections/{selection_id}/children", params=params)

    @contextmanager
    def stream(self, selection_id: str, ref: str = "", fmt: str = "") -> Iterator[httpx.Response]:
        """ファイルの内容を流して読む。大きなファイルはこちら。with の中で iter_bytes() する。

        Googleドキュメント・スプレッドシート・スライドは fmt で書き出す形式を選ぶ
        （ドキュメント: text / pdf / docx、スプレッドシート: csv / xlsx、スライド: pdf / pptx）。
        """
        params = {key: value for key, value in (("ref", ref), ("format", fmt)) if value}
        try:
            with self._client() as client:
                with client.stream("GET", f"/internal/google/selections/{selection_id}/content",
                                   params=params) as response:
                    if response.status_code >= 400:
                        response.read()
                    _raise(response)
                    yield response
        except httpx.HTTPError:
            raise DriveError(502, "ファイルの読み込み中に通信が途切れました。やり直してください。") from None

    def read(self, selection_id: str, ref: str = "", fmt: str = "", limit: int = MAX_READ_BYTES) -> bytes:
        """内容をまとめて読む。limit を超えるなら DriveError（巨大なファイルでメモリを使い切らない）。"""
        data = bytearray()
        with self.stream(selection_id, ref, fmt) as response:
            for chunk in response.iter_bytes():
                data.extend(chunk)
                if len(data) > limit:
                    raise DriveError(413, f"ファイルが大きすぎます（{limit // (1024 * 1024)}MBまで）。")
        return bytes(data)
