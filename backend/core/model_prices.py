"""管理者の操作時だけ公開カタログを取得する。外部にはモデル名や契約情報を送らない。"""
import json
from datetime import date
from math import isfinite

import httpx

CATALOG = "https://models.dev/api.json"
FX = "https://api.frankfurter.dev/v2/rate/USD/JPY"


def _fetch(client, url, limit):
    data = bytearray()
    with client.stream("GET", url) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes(chunk_size=65536):
            if len(data) + len(chunk) > limit:
                raise ValueError("response too large")
            data.extend(chunk)
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ValueError("invalid response")
    return result


def _positive(value):
    return type(value) in (float, int) and 0 < value <= 1e6 and isfinite(value)


def lookup(models, settings):
    with httpx.Client(timeout=12) as client:
        fx = _fetch(client, FX, 4096)
        yen = fx.get("rate")
        if fx.get("base") != "USD" or fx.get("quote") != "JPY" or not _positive(yen):
            raise ValueError("invalid currency")
        day = date.fromisoformat(str(fx.get("date")))
        catalog = _fetch(client, CATALOG, 24 * 1024 * 1024)

    prices = {}
    for role in models:
        name = role.model
        sources = {
            "gemini": [("google", name, "Gemini API")],
            "claude": [("anthropic", name, "Anthropic API")],
            "codex": [("openai", name, "OpenAI API（Codexの参考値）")],
        }.get(role.provider, [])
        if role.provider == "gemini" and settings.gemini_api_backend == "vertex":
            sources = [("google-vertex", name, "Vertex AI"), ("google", name, "Gemini API（Vertex AIの参考値）")]
        if role.provider == "claude" and settings.claude_backend == "vertex":
            sources = [("google-vertex-anthropic", key, "Vertex AI") for key in (name, name + "@default")]
            sources.append(("anthropic", name, "Anthropic API（Vertex AIの参考値）"))
        for provider, model, label in sources:
            entry = catalog.get(provider, {})
            if not isinstance(entry, dict) or not isinstance(entry.get("models"), dict):
                continue
            record = entry["models"].get(model)
            cost = record.get("cost") if isinstance(record, dict) else None
            if not isinstance(cost, dict) or not all(_positive(cost.get(k)) for k in ("input", "output")):
                continue
            rate = {k: round(cost[k] * yen, 4) for k in ("input", "output")}
            if _positive(cost.get("cache_read")):
                rate["cached"] = round(cost["cache_read"] * yen, 4)
            if all(0 < v <= 1e9 for v in rate.values()):
                prices[f"{role.provider}:{name}"] = {**rate, "source": label}
                break
    return {"date": day.isoformat(), "yen": yen, "prices": prices}
