from backend.tests.test_admin_project_view import context, login
from backend.core.db import Project, TenantLlmSetting


def test_code_review(context, monkeypatch):
    client, (pid, _, _, _) = context
    base = f"/api/projects/{pid}/spec"
    login(client, "owner@example.com")
    with client.app.state.sessions.begin() as db:
        p = db.get(Project, pid)
        db.add(TenantLlmSetting(tenant_id=p.tenant_id, kind="default_provider", value={"provider": "claude"}))
        p.fields = [{"name": "商品", "kind": "text", "required": True}]
        p.status, p.approved_revision = "approved", 1
        p.tables = [{"kind": "record", "name": "注文", "fields": p.fields}]
    from backend.api.tenant_llm import generation_settings
    def configured(*args, **kwargs):
        return generation_settings(*args, **kwargs).model_copy(update={
            "claude_enabled": True, "vertex_project": "test", "vertex_model": "gemini-default",
            "gemini_models": "gemini-a,gemini-b", "vertex_location": "global",
            "gemini_api_backend": "vertex", "codex_enabled": False})
    monkeypatch.setattr("backend.api.spec_review.generation_settings", configured)
    state = client.get(base).json()
    assert state["default_provider"] == "claude" and state["providers"] == ["gemini", "claude"]
    assert client.post(base+"/analyze", json={"revision": 1, "provider": "codex"}).status_code == 403
    assert client.post(base+"/analyze", json={"revision": 1, "provider": "unknown"}).status_code == 422
    assert client.get(base+"/models?provider=codex").status_code == 403
    choices = client.get(base+"/models?provider=gemini").json()
    assert choices["models"] == ["gemini-default", "gemini-a", "gemini-b"]
    assert choices["default"] == "gemini-default"
    assert "claude-opus-5-5" in client.get(base+"/models?provider=claude").json()["models"]
    assert client.post(base+"/analyze", json={"revision": 1, "provider": "gemini", "model": "claude-opus-5-5"}).status_code == 422
    calls = []
    source = "backend/app.py"
    entries = [(source, 'password="do-not-send"\nclass Test: pass'), ("backend/secrets.py", "private")]
    async def current(*args):
        return entries
    async def answer(settings, uid, method, path, body, **kwargs):
        assert body["review"]
        calls.append(body["provider"])
        if body["provider"] == "gemini":
            assert body["model"] == "gemini-b"
        assert "do-not-send" not in body["context"] and "private" not in body["context"]
        blank = dict(text="", sources=[])
        return dict(purpose=blank, prompt=blank, markdown=dict(text="## 注文仕様", sources=[source]),
                    tables=[dict(table=dict(kind="master", name="商品", fields=[dict(name="名称")]), sources=[source])],
                    requirements=[dict(statement="存在しない要件", sources=["absent.py"])],
                    removed_tables=[dict(name="注文", sources=[source])], notes=[])
    monkeypatch.setattr("backend.api.spec_review.current_code", current)
    monkeypatch.setattr("backend.api.spec_review.controller", answer)
    assert client.post(base+"/analyze", json={"revision": 1}).json()["provider"] == "claude"
    review = client.post(base+"/analyze", json={"revision": 1, "provider": "gemini", "model": "gemini-b"}).json()
    assert review["model"] == "gemini-b"
    assert review["provider"] == "gemini" and calls == ["claude", "gemini"]
    assert client.get(base).json()["default_provider"] == "claude"
    assert [c["kind"] for c in review["changes"]] == ["spec_markdown", "table", "table"]
    assert review["changes"][-1]["destructive"]
    assert client.get(base).json()["versions"] == []
    apply = dict(revision=1, review_id=review["id"], selected=[0, 1])
    entries.append(("frontend/src/view.ts", "changed"))
    assert client.post(base+"/apply", json=apply).status_code == 409
    entries.pop()
    assert client.post(base+"/apply", json={**apply, "selected":[2]}).status_code == 422
    result = client.post(base+"/apply", json=apply).json()
    assert result["status"] == "draft" and result["spec_revision"] == 2
    assert result["spec_markdown"] == "## 注文仕様" and len(result["tables"]) == 2
    assert client.post(base+"/apply", json=apply).status_code == 409
    assert client.get(base).json()["review"]["status"] == "partial"
    assert client.get(base+"/versions/1").json()["spec_markdown"] is None
    assert client.put(base+"/document", json=dict(revision=2, markdown="# 編集後")).status_code == 200
    restored = client.post(base+"/versions/1/restore", json={"revision":3}).json()
    assert restored["revision"] == 4 and len(restored["tables"]) == 1 and not restored["spec_markdown"]
    assert client.get(base+"/versions/3").json()["spec_markdown"] == "# 編集後"
    login(client, "other@example.com")
    assert client.get(base).status_code == 404
    assert client.post(base+"/analyze", json={"revision":4}).status_code == 404


def test_worker_selects_review_schema(tmp_path, monkeypatch):
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from backend.worker.agent import create_agent
    from backend.tests.test_codex_generation import settings
    from backend.domain.spec_review import ReviewResult

    cfg = settings(tmp_path)

    calls = []
    async def reply(agent, provider, schema, instruction, contents, *, model):
        assert model == "gpt-test"
        from backend.domain.spec_review import parse_review
        calls.append(provider)
        if len(calls) == 1:
            return parse_review('{"markdown":')
        assert provider == "codex" and schema is ReviewResult
        blank = {"text": "", "sources": []}
        return schema(purpose=blank, prompt=blank, markdown=blank, tables=[],
                      requirements=[], removed_tables=[], notes=["確認済み"])

    monkeypatch.setattr("backend.worker.agent.structured_reply", reply)
    with TestClient(create_agent(cfg)) as client:
        response = client.post(f"/projects/{uuid4()}/analyze-sources",
            headers={"Authorization": "Bearer " + cfg.token.get_secret_value()},
            json={"review": True, "provider": "codex", "model": "gpt-test", "context": "{}"})
        assert calls == ["codex", "codex"]
        assert response.json()["notes"] == ["確認済み"]


def test_spec_migration_preserves_project():
    from importlib import import_module
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, inspect
    module = import_module("backend.migrations.versions.0011_spec_documents")
    with create_engine("sqlite://").begin() as conn:
        conn.exec_driver_sql("CREATE TABLE projects (id VARCHAR(36) PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO projects (id) VALUES ('original')")
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
            assert "spec_versions" in inspect(conn).get_table_names()
            assert conn.exec_driver_sql("SELECT id, spec_markdown, spec_review FROM projects").one() == ("original", None, None)
            module.downgrade()
            assert conn.exec_driver_sql("SELECT * FROM projects").one() == ("original",)


def test_review_preserves_mermaid_and_skips_whole_invalid_table():
    import json
    import pytest
    from backend.domain.spec_review import parse_review
    paths = ["backend/main.py"]
    document = "## 仕様\n```mermaid\nflowchart LR\n A --> B\n```"
    data = dict(markdown=dict(text=document, sources=paths),
                tables=[dict(table=dict(name="商品", fields=[dict(name="単価"), dict(name="")]), sources=paths)],
                requirements=[dict(statement="商品を登録する", sources=paths),
                              dict(statement="不正", sources=paths)])
    for text in (json.dumps(data), "```json\n" + json.dumps(data) + "\n```"):
        review = parse_review(text)
        assert review.markdown.text == document and review.markdown.sources == paths
        assert not review.tables and review.notes and len(review.requirements) == 1
    for text in ('{}', '{"tables":[{}]}', '{"markdown":', ''):
        with pytest.raises(ValueError):
            parse_review(text)


def test_gemini_review_retries_truncation_and_reads_parsed_result(tmp_path, monkeypatch, caplog):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from backend.worker.agent import create_agent
    from backend.tests.test_codex_generation import settings

    cfg = settings(tmp_path)
    gemini = AsyncMock()
    generate = gemini.__aenter__.return_value.models.generate_content
    generate.side_effect = [
        SimpleNamespace(text="private-response", candidates=[SimpleNamespace(finish_reason="MAX_TOKENS")]),
        SimpleNamespace(parsed={"markdown": {"text": "## 商品管理", "sources": "./backend/app.py"}}),
        SimpleNamespace(candidates=[SimpleNamespace(finish_reason="SAFETY")]),
    ]
    monkeypatch.setattr("backend.worker.gemini_agent.configured_client", lambda: SimpleNamespace(aio=gemini))
    with TestClient(create_agent(cfg)) as client:
        url = f"/projects/{uuid4()}/analyze-sources"
        headers = {"Authorization": "Bearer " + cfg.token.get_secret_value()}
        body = {"review": True, "provider": "gemini", "model": "gemini-b", "context": "{}"}
        response = client.post(url, headers=headers, json=body)
        assert response.json()["markdown"]["sources"] == ["backend/app.py"]
        assert response.json()["model"] == "gemini-b"
        assert all(call.kwargs["model"] == "gemini-b" for call in generate.await_args_list)
        assert generate.await_count == 2 and "private-response" not in caplog.text
        assert client.post(url, headers=headers, json=body).status_code == 503
        assert generate.await_count == 3


def test_codex_review_models(context, monkeypatch):
    client, (pid, _, _, _) = context
    login(client, "owner@example.com")
    base = f"/api/projects/{pid}/spec"
    with client.app.state.sessions() as db:
        project = db.get(Project, pid)
        tenant, owner = project.tenant_id, project.owner_id

    async def catalog(settings, uid, method, path, *, tenant_id):
        assert (uid, tenant_id, method, path) == (owner, tenant, "GET", "/models")
        return {"models": [{"id": "gpt-test", "provider": "codex"}]}

    monkeypatch.setattr("backend.api.spec_review.controller", catalog)
    assert client.get(base + "/models?provider=codex").json()["models"] == ["gpt-test"]
    assert client.post(base + "/analyze", json={"revision": 1, "provider": "codex", "model": "gpt-other"}).status_code == 422
