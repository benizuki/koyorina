"""Claude の選べるモデル。APIキーの方式なら、Anthropic の一覧から使えるものを取る。

取れないとき（Vertex AI はこの一覧に対応しない、キーが環境側にしかない、通信の失敗など）は
下の MODELS を出す。画面を開くたびに問い合わせないよう、結果はキーごとに覚えておく。
"""
import hashlib
import json
import logging
import re
import time

import httpx

from backend.domain.tenant_ai import MODEL_PATTERN

logger = logging.getLogger("koyorina.claude-models")
URL = "https://api.anthropic.com/v1/models"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# 一覧を取れないときの候補。どれも EFFORTS のすべてに対応する。新しい世代が出たら先頭に足す。
MODELS = ("claude-opus-5-6", "claude-sonnet-5-6", "claude-fable-5-2", "claude-haiku-5-5",
          "claude-opus-5-5", "claude-sonnet-5-5", "claude-sonnet-5")
KEEP_SECONDS = 3600
RETRY_SECONDS = 60
MAX_BYTES = 4 * 1024 * 1024
_cache: dict[str, dict] = {}


def builtin() -> dict[str, list[str]]:
    return {name: list(EFFORTS) for name in MODELS}


def _supported(value) -> bool:
    return isinstance(value, dict) and value.get("supported") is True


def parse(body) -> dict[str, list[str]]:
    """{モデル名: 使える思考の深さ}。並びは応答のまま（新しい順）。"""
    found = {}
    for item in body["data"]:
        name = item.get("id")
        if not isinstance(name, str) or not re.fullmatch(MODEL_PATTERN, name) or item.get("lifecycle") == "retired":
            continue
        effort = (item.get("capabilities") or {}).get("effort") or {}
        found[name] = [level for level in EFFORTS if _supported(effort) and _supported(effort.get(level))]
    if not found:
        raise ValueError("no models")
    return found


def _fetch(key: str) -> dict[str, list[str]]:
    with httpx.Client(timeout=5) as client:
        response = client.get(URL, params={"limit": 1000},
                              headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
        response.raise_for_status()
        if len(response.content) > MAX_BYTES:
            raise ValueError("response too large")
        return parse(response.json())


def _key(settings) -> str:
    if getattr(settings, "claude_backend", "api_key") == "vertex":
        return ""
    secret = getattr(settings, "claude_api_key", None)
    return secret.get_secret_value() if secret else ""


def listing(settings) -> tuple[dict[str, list[str]], str]:
    """(モデル, 出どころ)。出どころは api / builtin（問い合わせ先が無い）/ failed（取得に失敗）。

    失敗したときも、同じキーで前に取れた一覧があればそれを使う。通信を待つので、
    非同期の処理からはスレッドで呼ぶ。
    """
    key = _key(settings)
    if not key:
        return builtin(), "builtin"
    mark = hashlib.sha256(key.encode()).hexdigest()
    entry = _cache.get(mark)
    if entry is None or time.monotonic() >= entry["until"]:
        try:
            entry = {"models": _fetch(key), "until": time.monotonic() + KEEP_SECONDS}
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError) as exc:
            # キーや応答の本文は残さない。
            logger.warning("claude_model_list_failed %s", json.dumps({
                "exception": type(exc).__name__,
                "status": exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None}))
            entry = {"models": (entry or {}).get("models"), "until": time.monotonic() + RETRY_SECONDS}
        _cache[mark] = entry
    return (entry["models"], "api") if entry["models"] else (builtin(), "failed")


def candidates(settings) -> dict:
    """設定画面の候補。builtin は、保存前に Vertex AI へ切り替えたときに使う。"""
    models, source = listing(settings)
    return {"models": list(models), "source": source, "builtin": list(MODELS)}


def options(settings) -> list[dict]:
    """開発画面の選択肢。設定したモデルを先頭（既定）にする。"""
    where = "Vertex AI" if settings.claude_backend == "vertex" else "Anthropic API"
    models, _ = listing(settings)
    chosen = settings.claude_model
    # 手入力したモデルは一覧に無くても出す。
    names = [name for name in dict.fromkeys([chosen, *models]) if name]
    result = []
    for name in names:
        efforts = models.get(name, list(EFFORTS))
        result.append({"id": name, "label": f"{name}（Claude・{where}）", "provider": "claude",
                       "description": "Claude Agent SDK で生成します。コマンドは実行しません。",
                       "efforts": efforts, "default_effort": "high" if "high" in efforts else "",
                       "is_default": False})
    return result
