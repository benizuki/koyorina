from backend.tests.test_collaborators import context, login
from backend.tests.test_projects import INPUT


def test_draft_edits_and_interview_share_the_first_edition(context, monkeypatch):
    client, _, _ = context
    login(client, "owner@example.com")
    project = client.post("/api/projects", json=INPUT).json()
    path = "/api/projects/" + project["id"]
    assert project["spec_revision"] == 1

    saved = client.put(path, json=INPUT | {"revision": project["revision"]}).json()

    async def completed(*args, **kwargs):
        return {"status": "completed", "result": INPUT}

    monkeypatch.setattr("backend.api.projects.controller", completed)
    applied = client.post(path + "/interview/apply", json={"revision": saved["revision"]}).json()
    assert applied["spec_revision"] == 1
    assert client.post(path + "/approve", json={"revision": saved["revision"]}).status_code == 409
    approved = client.post(path + "/approve", json={"revision": applied["revision"]}).json()
    assert approved["status"] == "approved" and approved["spec_revision"] == 1
    revision = approved["revision"]
    for name in ("備品貸出一覧", "備品貸出台帳"):
        edited = client.put(path, json=INPUT | {"name": name, "revision": revision}).json()
        assert edited["spec_revision"] == 2
        revision = edited["revision"]
    assert client.post(path + "/approve", json={"revision": revision}).json()["spec_revision"] == 2
