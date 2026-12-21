import httpx
import pytest

from backend.core import model_prices
from backend.tests.test_admin_project_view import context, login

PATH = "/api/system/generation-roles/prices"
MODELS = [{"provider": "gemini", "model": "gemini-4-neon"},
          {"provider": "gemini", "model": "gemini-helium"},
          {"provider": "openai_compatible", "model": "private-model"}]


def test_price_preview_only_admin_and_no_external_model_identifiers(context, monkeypatch):
    client, _ = context
    calls = []
    def respond(request):
        calls.append(str(request.url))
        if str(request.url) == model_prices.FX:
            return httpx.Response(200, json={"date": "2026-12-18", "base": "USD", "quote": "JPY", "rate": 150})
        return httpx.Response(200, json={
            "google-vertex": {"models": {"gemini-4-neon": {"cost": {"input": 3, "output": 15, "cache_read": 0.15}}}},
            "google": {"models": {"gemini-helium": {"cost": {"input": 1.5, "output": 7.5}}}}})
    original = httpx.Client
    monkeypatch.setattr(model_prices.httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(respond), **kw))
    login(client, "owner@example.com")
    assert client.post(PATH, json=MODELS).status_code == 403
    assert not calls
    login(client, "admin@example.com")
    assert client.post(PATH, json=MODELS * 6).status_code == 422
    result = client.post(PATH, json=MODELS).json()
    assert calls == [model_prices.FX, model_prices.CATALOG]
    assert result["prices"] == {
        "gemini:gemini-4-neon": {"source": "Vertex AI", "input": 450, "output": 2250, "cached": 22.5},
        "gemini:gemini-helium": {"source": "Gemini API（Vertex AIの参考値）", "input": 225, "output": 1125}}
    assert client.get("/api/system/generation-roles").json() == {"roles": None}


@pytest.mark.parametrize("error", [httpx.ReadTimeout("timeout"), ValueError("invalid")])
def test_price_failure_is_recoverable(context, monkeypatch, error):
    client, _ = context
    login(client, "admin@example.com")
    def fail(*args):
        raise error
    monkeypatch.setattr(model_prices, "_fetch", fail)
    assert client.post(PATH, json=MODELS).status_code == 502
