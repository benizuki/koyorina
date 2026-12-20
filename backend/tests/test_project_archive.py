import asyncio
import io
import zipfile
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from backend.core.db import GenerationJob, Project, Tenant, UserTenant
from backend.domain.project_archive import pack, unpack
from backend.domain.projects import ProjectInput
from backend.tests.test_admin_project_view import context, login
from backend.tests.test_api import INPUT
from backend.tests.test_codex_generation import BUNDLE, FakeBridge, settings as agent_settings
from backend.worker.agent import Agent, GenerationInput, create_agent


def test_transfer_and_continue(context, tmp_path, monkeypatch):
    client, _ = context
    login(client, "owner@example.com")
    original = client.post("/api/projects", json=INPUT | {"app_slug": "test-app"}).json()
    url = "/api/projects/" + original["id"]
    draft = client.get(url + "/project-archive")
    assert draft.status_code == 200
    manifest, sources = unpack(draft.content)
    spec = manifest.specification
    assert spec.name == original["name"] and not sources.files
    assert manifest.development_complete is False

    code = [("frontend/src/Feature.vue", "<template>開発途中</template>")]
    data = pack(spec, code)
    headers = {"Content-Type": "application/zip"}
    dest = "/api/projects/import-archive?app_slug=import-test&tenant_id=" + original["tenant_id"]
    count = len(client.get("/api/projects").json())
    assert client.post(dest, headers=headers, content=data).status_code == 403
    assert len(client.get("/api/projects").json()) == count

    cfg = agent_settings(tmp_path / "worker")
    with TestClient(create_agent(cfg), headers={"Authorization": "Bearer " + cfg.token.get_secret_value()}) as worker:
        async def relay(settings, user_id, method, path, body=None, **kwargs):
            assert kwargs["tenant_id"] == original["tenant_id"]
            response = worker.request(method, path, json=body)
            response.raise_for_status()
            return response.json()
        monkeypatch.setattr("backend.api.generation.controller", relay)
        source = Agent(cfg).workspace_path(original["id"]) / code[0][0]
        source.parent.mkdir(parents=True)
        source.write_text(code[0][1], encoding="utf-8")
        with client.app.state.sessions.begin() as db:
            db.add(GenerationJob(project_id=original["id"], owner_id=original["owner_id"],
                                 revision=1, status="failed", specification=spec.model_dump()))
        exported = client.get(url + "/project-archive")
        assert exported.status_code == 200
        data = exported.content
        client.app.state.settings = client.app.state.settings.model_copy(update={"local_codex_enabled": True})
        saved = client.post(dest, headers=headers, content=data)
        assert saved.status_code == 201, saved.text
        project = saved.json()
        assert project["id"] != original["id"] and project["status"] == "draft"
        assert client.get(f"/api/projects/{project['id']}/jobs").json() == []
        workspace = Agent(cfg).workspace_path(UUID(project["id"]))
        assert (workspace / code[0][0]).read_text(encoding="utf-8") == code[0][1]
        new_url = "/api/projects/" + project["id"]
        assert unpack(client.get(new_url + "/project-archive").content)[1].files == dict(code)
        assert client.post(new_url + "/approve", json={"revision": 1}).status_code == 200

        async def continue_generation():
            agent = Agent(cfg, FakeBridge)
            payload = GenerationInput(project_id=project["id"], job_id=uuid4(), specification=spec)
            await agent.start_generation(payload)
            await agent.task
            assert agent.job_status(payload.job_id)["status"] == "generated"
            assert (workspace / code[0][0]).read_text(encoding="utf-8") == code[0][1]
            await agent.close()

        asyncio.run(continue_generation())


@pytest.mark.parametrize(("source_type", "legacy_zip", "later_failure"), [
    ("managed_codex", False, True),
    ("managed_codex", True, False),
    ("local_codex", False, False),
])
def test_completed_archive_starts_preview_without_regeneration(
    context, monkeypatch, source_type, legacy_zip, later_failure,
):
    client, _ = context
    login(client, "owner@example.com")
    original = client.post("/api/projects", json=INPUT | {"app_slug": "test-app"}).json()
    url = "/api/projects/" + original["id"]
    assert client.post(url + "/approve", json={"revision": original["revision"]}).status_code == 200
    client.app.state.settings = client.app.state.settings.model_copy(update={
        "local_codex_enabled": True, "preview_enabled": True, "preview_backend": "controller",
    })
    spec = ProjectInput(**INPUT)
    with client.app.state.sessions.begin() as db:
        source = db.get(Project, original["id"])
        job = GenerationJob(project_id=source.id, owner_id=source.owner_id, revision=source.spec_revision,
                            status="generated", specification=spec.model_dump(), source_type=source_type,
                            artifact=BUNDLE if source_type == "local_codex" else None)
        target = Tenant(name="Migration target")
        db.add_all([job, target])
        db.flush()
        completed_id, target_id = job.id, target.id
        db.add(UserTenant(user_id=source.owner_id, tenant_id=target_id, role="developer"))
        if later_failure:
            db.add(GenerationJob(project_id=source.id, owner_id=source.owner_id, revision=source.spec_revision,
                                 status="failed", specification=spec.model_dump()))

    imported_sources = []
    async def controller(settings, user_id, method, path, body=None, *, tenant_id):
        if method == "GET" and path == f"/jobs/{completed_id}/bundle" and source_type == "managed_codex":
            assert tenant_id == original["tenant_id"]
            return BUNDLE
        if method == "POST" and path.endswith("/import-sources"):
            assert tenant_id == target_id
            imported_sources.append(body["files"])
            return {"status": "imported"}
        raise AssertionError(path)
    monkeypatch.setattr("backend.api.generation.controller", controller)
    exported = client.get(url + "/project-archive")
    assert exported.status_code == 200
    manifest, sources = unpack(exported.content)
    assert manifest.specification_approved is True
    assert manifest.development_complete is True
    payload = pack(spec, sources.files.items()) if legacy_zip else exported.content
    imported = client.post(f"/api/projects/import-archive?app_slug=import-test&tenant_id={target_id}",
                           headers={"Content-Type": "application/zip"},
                           content=payload)
    assert imported.status_code == 201, imported.text
    new = imported.json()
    assert new["id"] != original["id"]
    assert new["tenant_id"] == target_id
    assert new["status"] == "approved" and new["approved_revision"] == new["revision"]
    assert imported_sources == [sources.files]
    new_url = "/api/projects/" + new["id"]
    jobs = client.get(new_url + "/jobs").json()
    assert len(jobs) == 1
    job = jobs[0]
    assert (job["status"], job["source_type"], job["revision"]) == (
        "generated", "imported_archive", new["spec_revision"])

    async def start(project_id, bundle, job_id, environment, tenant_id):
        assert (project_id, job_id, tenant_id) == (new["id"], job["id"], target_id)
        assert {file.path: file.content for file in bundle.files} == sources.files
        return {"state": "starting", "job_id": job_id}
    monkeypatch.setattr("backend.api.preview.backend", lambda settings: SimpleNamespace(start=start))
    preview = client.post(f"{new_url}/jobs/{job['id']}/preview", json={})
    assert preview.status_code == 202, preview.text
    assert preview.json()["job_id"] == job["id"]
    exported_again = client.get(new_url + "/project-archive")
    assert exported_again.status_code == 200
    assert unpack(exported_again.content) == (manifest, sources)


def test_approved_specification_without_generated_code_stays_approved(context):
    client, _ = context
    login(client, "owner@example.com")
    original = client.post("/api/projects", json=INPUT | {"app_slug": "test-app"}).json()
    url = f"/api/projects/{original['id']}"
    assert client.post(url + "/approve", json={"revision": original["revision"]}).status_code == 200
    exported = client.get(url + "/project-archive")
    assert exported.status_code == 200
    manifest, sources = unpack(exported.content)
    assert manifest.specification_approved is True
    assert manifest.development_complete is False and not sources.files
    imported = client.post("/api/projects/import-archive?app_slug=import-test", headers={"Content-Type": "application/zip"},
                           content=exported.content)
    assert imported.status_code == 201
    project = imported.json()
    assert project["status"] == "approved" and project["approved_revision"] == project["revision"]
    assert client.get(f"/api/projects/{project['id']}/jobs").json() == []


def test_explicitly_incomplete_archive_stays_draft_even_with_valid_sources(context, monkeypatch):
    client, _ = context
    login(client, "owner@example.com")
    client.app.state.settings = client.app.state.settings.model_copy(update={"local_codex_enabled": True})
    async def controller(*args, **kwargs):
        return {"status": "imported"}
    monkeypatch.setattr("backend.api.generation.controller", controller)
    payload = pack(ProjectInput(**INPUT),
                   [(file["path"], file["content"]) for file in BUNDLE["files"]],
                   development_complete=False)
    result = client.post("/api/projects/import-archive?app_slug=import-test", headers={"Content-Type": "application/zip"},
                         content=payload)
    assert result.status_code == 201
    assert result.json()["status"] == "draft"
    assert client.get(f"/api/projects/{result.json()['id']}/jobs").json() == []


def test_archive_rejects_invalid_paths_before_creating_project(context):
    client, _ = context
    login(client, "owner@example.com")
    original = pack(ProjectInput(**INPUT), [])
    buf = io.BytesIO(original)
    with zipfile.ZipFile(buf, "a") as archive:
        archive.writestr("source/../outside.py", "pass")
    count = len(client.get("/api/projects").json())
    assert client.post("/api/projects/import-archive?app_slug=import-test", headers={"Content-Type": "application/zip"},
                       content=buf.getvalue()).status_code == 422
    assert len(client.get("/api/projects").json()) == count


def test_project_zip_transfers_current_document_without_review_history(context):
    client, _ = context
    login(client, "owner@example.com")
    original = client.post("/api/projects", json=INPUT | {"app_slug": "test-app"}).json()
    url = "/api/projects/" + original["id"]
    markdown = "## 検査仕様\n\n- 合格数を集計する"
    saved = client.put(url + "/spec/document", json={"revision": original["revision"], "markdown": markdown})
    assert saved.status_code == 200
    assert client.post(url + "/approve", json={"revision": saved.json()["revision"]}).status_code == 200
    assert client.get(url + "/spec").json()["versions"]
    with client.app.state.sessions.begin() as db:
        source = db.get(Project, original["id"])
        source.spec_review = {"tenant": source.tenant_id, "revision": source.revision, "status": "pending"}
    archive = client.get(url + "/project-archive")
    assert unpack(archive.content)[0].specification.spec_markdown == markdown
    dest = "/api/projects/import-archive?app_slug=import-test&tenant_id=" + original["tenant_id"]
    imported = client.post(dest, headers={"Content-Type": "application/zip"}, content=archive.content)
    assert imported.status_code == 201
    project = imported.json()
    assert project["spec_markdown"] == markdown and project["status"] == "approved"
    state = client.get("/api/projects/" + project["id"] + "/spec").json()
    assert state["versions"] == [] and state["review"] is None and state["analysis"] is None
