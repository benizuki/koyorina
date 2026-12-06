import asyncio
import io
import zipfile
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from backend.core.db import GenerationJob
from backend.domain.project_archive import pack, unpack
from backend.domain.projects import ProjectInput
from backend.tests.test_admin_project_view import context, login
from backend.tests.test_api import INPUT
from backend.tests.test_codex_generation import FakeBridge, settings as agent_settings
from backend.worker.agent import Agent, GenerationInput, create_agent


def test_transfer_and_continue(context, tmp_path, monkeypatch):
    client, _ = context
    login(client, "owner@example.com")
    original = client.post("/api/projects", json=INPUT).json()
    url = "/api/projects/" + original["id"]
    draft = client.get(url + "/project-archive")
    assert draft.status_code == 200
    spec, sources = unpack(draft.content)
    assert spec.name == original["name"] and not sources.files

    code = [("frontend/src/Feature.vue", "<template>開発途中</template>")]
    data = pack(spec, code)
    headers = {"Content-Type": "application/zip"}
    dest = "/api/projects/import-archive?tenant_id=" + original["tenant_id"]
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
        source.write_text(code[0][1])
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
        workspace = Agent(cfg).workspace_path(UUID(project["id"]))
        assert (workspace / code[0][0]).read_text() == code[0][1]
        new_url = "/api/projects/" + project["id"]
        assert unpack(client.get(new_url + "/project-archive").content)[1].files == dict(code)
        assert client.post(new_url + "/approve", json={"revision": 1}).status_code == 200

        async def continue_generation():
            agent = Agent(cfg, FakeBridge)
            payload = GenerationInput(project_id=project["id"], job_id=uuid4(), specification=spec)
            await agent.start_generation(payload)
            await agent.task
            assert agent.job_status(payload.job_id)["status"] == "generated"
            assert (workspace / code[0][0]).read_text() == code[0][1]
            await agent.close()

        asyncio.run(continue_generation())


def test_archive_rejects_invalid_paths_before_creating_project(context):
    client, _ = context
    login(client, "owner@example.com")
    original = pack(ProjectInput(**INPUT), [])
    buf = io.BytesIO(original)
    with zipfile.ZipFile(buf, "a") as archive:
        archive.writestr("source/../outside.py", "pass")
    count = len(client.get("/api/projects").json())
    assert client.post("/api/projects/import-archive", headers={"Content-Type": "application/zip"},
                       content=buf.getvalue()).status_code == 422
    assert len(client.get("/api/projects").json()) == count
