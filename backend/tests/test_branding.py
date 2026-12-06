import base64

import pytest

from backend.tests.test_admin_project_view import context, login

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC")
PATH = "/api/system/login-art"


@pytest.mark.parametrize("kind", ["dark", "wordmark"])
def test_login_art_theme_lifecycle(context, kind):
    client, _ = context
    assert client.get(PATH).json() == {}
    headers = {"Content-Type": "image/png"}
    url = f"{PATH}/{kind}"
    assert client.put(url, headers=headers, content=PNG).status_code == 401
    login(client, "owner@example.com")
    assert client.put(url, headers=headers, content=PNG).status_code == 403
    login(client, "admin@example.com")
    assert client.put(url, headers=headers, content=PNG).status_code == 204
    assert client.put(url, headers=headers, content=PNG).status_code == 204
    assert client.put(url, headers=headers, content=PNG[:-1]).status_code == 422
    assert client.post("/auth/logout", json={}).is_success
    assert list(client.get(PATH).json()) == [kind]
    assert client.get(url).content == PNG
    assert client.get(PATH + "/light").status_code == 404
    login(client, "admin@example.com")
    assert client.request("DELETE", url, json={}).status_code == 204
    assert client.get(PATH).json() == {}


def test_runtime_display_name(monkeypatch, request):
    monkeypatch.setenv("APP_DISPLAY_NAME", "社内アプリ工房")
    client, _ = request.getfixturevalue("context")
    assert client.get("/api/config").json()["app_display_name"] == "社内アプリ工房"
