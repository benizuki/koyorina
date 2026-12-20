from backend.tests.test_admin_project_view import context, login
from backend.tests.test_api import INPUT
from backend.domain.purpose_draft import SlugDraft


def test_slug_required_and_normalized(context):
    client, _ = context
    login(client, "owner@example.com")
    assert client.post("/api/projects", json=INPUT).status_code == 422
    for bad in ("", " ", "a--b", "-app", "日本語", "a_b", "x" * 33):
        assert client.post("/api/projects", json={**INPUT, "app_slug": bad}).status_code == 422
    project = client.post("/api/projects", json={**INPUT, "app_slug": " Test-App "}).json()
    assert project["app_slug"] == "test-app"
    assert project["image_name"] == "test-app-" + project["id"][:6]
    path = "/api/projects/" + project["id"]
    assert client.get(path + "/app-name").json()["locked"] is False
    assert client.put(path + "/app-name", json={"slug": "new-name"}).is_success
    assert client.get(path).json()["app_slug"] == "new-name"
    assert client.get(path).json()["revision"] == 1
    archive = client.get(path + "/project-archive").content
    headers = {"Content-Type": "application/zip"}
    for query in ("", "?app_slug=", "?app_slug=a_b"):
        assert client.post("/api/projects/import-archive" + query, content=archive, headers=headers).status_code == 422
    imported = client.post("/api/projects/import-archive?app_slug=New-Copy", content=archive, headers=headers)
    assert imported.status_code == 201 and imported.json()["app_slug"] == "new-copy"


def test_legacy_first_name_and_suggestion(context, monkeypatch):
    client, (pid, *_) = context
    login(client, "owner@example.com")
    path = f"/api/projects/{pid}/app-name"
    assert client.get(path).json()["app_slug"] is None
    client.app.state.settings.vertex_model = "test-model"
    monkeypatch.setattr("backend.api.projects.gemini_available", lambda _: True)
    async def draft(value, settings):
        assert value.model_dump() == {"kind": "app_slug", "name": "備品管理"}
        return SlugDraft(app_slug="Asset-Tracker")
    monkeypatch.setattr("backend.api.projects.draft_purpose", draft)
    result = client.post("/api/projects/purpose-draft", json={"kind": "app_slug", "name": "備品管理"})
    assert result.json() == {"app_slug": "asset-tracker"}
    assert client.get(path).json()["app_slug"] is None
    assert client.put(path, json={"slug": "assets"}).is_success
