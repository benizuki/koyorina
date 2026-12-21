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
            "gemini_models": "gemini-a,gemini-4-neon", "vertex_location": "global",
            "gemini_api_backend": "vertex", "codex_enabled": False})
    monkeypatch.setattr("backend.api.spec_review.generation_settings", configured)
    state = client.get(base).json()
    assert state["default_provider"] == "claude" and state["providers"] == ["gemini", "claude"]
    assert client.post(base+"/analyze", json={"revision": 1, "provider": "codex"}).status_code == 403
    assert client.post(base+"/analyze", json={"revision": 1, "provider": "unknown"}).status_code == 422
    assert client.get(base+"/models?provider=codex").status_code == 403
    choices = client.get(base+"/models?provider=gemini").json()
    assert choices["models"] == ["gemini-default", "gemini-a", "gemini-4-neon"]
    assert choices["default"] == "gemini-default"
    assert choices["efforts"]["gemini-4-neon"] == ["low", "medium", "high"]
    assert not choices["efforts"]["gemini-a"]
    for model, effort in [("gemini-4-neon", "minimal"), ("gemini-a", "low"), ("", "low")]:
        assert client.post(base+"/analyze", json=dict(revision=1, provider="gemini", model=model, effort=effort)).status_code == 422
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
            assert body["model"] == "gemini-4-neon" and body["effort"] == "low"
        assert "do-not-send" not in body["context"] and "private" not in body["context"]
        blank = dict(text="", sources=[])
        return dict(purpose=blank, prompt=blank, markdown=dict(text="## 注文仕様", sources=[source]),
                    tables=[dict(table=dict(kind="master", name="商品", fields=[dict(name="名称")]), sources=[source])],
                    requirements=[dict(statement="存在しない要件", sources=["absent.py"])],
                    removed_tables=[dict(name="注文", sources=[source])], notes=[])
    monkeypatch.setattr("backend.api.spec_review.current_code", current)
    monkeypatch.setattr("backend.api.spec_review.controller", answer)
    assert client.post(base+"/analyze", json={"revision": 1}).json()["provider"] == "claude"
    review = client.post(base+"/analyze", json={"revision": 1, "provider": "gemini", "model": "gemini-4-neon", "effort": "low"}).json()
    assert review["model"] == "gemini-4-neon" and review["effort"] == "low"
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
    rejected = client.post(base+"/apply", json={**apply, "selected": [0, 1, 2]})
    assert rejected.status_code == 422
    assert "Value error" not in rejected.json()["error"]
    assert "削除" in rejected.json()["error"]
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
            progress = import_module("backend.migrations.versions.0015_spec_analysis")
            progress.upgrade()
            assert conn.exec_driver_sql("SELECT id, spec_analysis FROM projects").one() == ("original", None)
            progress.downgrade()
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
        body = {"review": True, "provider": "gemini", "model": "gemini-4-neon", "effort": "low", "context": "{}"}
        response = client.post(url, headers=headers, json=body)
        assert response.json()["markdown"]["sources"] == ["backend/app.py"]
        assert response.json()["model"] == "gemini-4-neon"
        assert all(call.kwargs["model"] == "gemini-4-neon" for call in generate.await_args_list)
        assert all(c.kwargs["config"].thinking_config.thinking_level.value == "LOW" for c in generate.await_args_list)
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


def test_codex_analysis_progress_and_failure(context, monkeypatch):
    import asyncio
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from fastapi import HTTPException

    client, (pid, _, _, _) = context
    login(client, "owner@example.com")
    base = f"/api/projects/{pid}/spec"
    url = base + "/analysis"
    payload = {"revision": 1, "provider": "codex", "model": "gpt-test"}
    entered, resume, response_sent = Event(), Event(), Event()

    # TestClient waits for background tasks. Observe the actual end of the HTTP body.
    from fastapi.testclient import TestClient

    async def observe(scope, receive, send):
        async def capture(message):
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                response_sent.set()
        await client.app(scope, receive, capture)

    source = "backend/main.py"

    async def current(*args):
        return [(source, "print(1)")]

    async def relay(settings, uid, method, path, body=None, **kwargs):
        if path == "/models":
            return {"models": [{"id": "gpt-test", "provider": "codex"}]}
        assert body["model"] == "gpt-test" and kwargs["timeout"] > 300
        entered.set()
        assert await asyncio.to_thread(resume.wait, 10)
        blank = dict(text="", sources=[])
        return dict(purpose=blank, prompt=blank, markdown=dict(text="## 仕様", sources=[source]),
                    tables=[], requirements=[], removed_tables=[], notes=[])

    monkeypatch.setattr("backend.api.spec_review.current_code", current)
    monkeypatch.setattr("backend.api.spec_review.controller", relay)
    with ThreadPoolExecutor(max_workers=1) as pool, TestClient(
        observe, base_url="https://forge.test", headers={"Origin": "https://forge.test"}, cookies=client.cookies
    ) as starter:
        started = pool.submit(starter.post, url, json=payload)
        try:
            assert entered.wait(5) and response_sent.is_set()
            job = client.get(url).json()
            assert job["stage"] == "ai" and job["files"] == 1 and job["status"] == "running"
            assert client.get(base).json()["analysis"]["id"] == job["id"]
            assert client.post(url, json=payload).status_code == 409
        finally:
            resume.set()
        assert started.result().status_code == 202
    result = client.get(url).json()
    assert result["status"] == "done" and result["review"]["id"] == job["id"]
    assert result["review"]["changes"][0]["after"] == "## 仕様"

    async def failure(*args):
        raise HTTPException(503, "ソースを取得できません。")

    monkeypatch.setattr("backend.api.spec_review.current_code", failure)
    assert client.post(url, json=payload).status_code == 202
    failed = client.get(url).json()
    assert failed["status"] == "failed" and failed["stage"] == "sources"
    assert failed["error"] == "ソースを取得できません。"
    assert client.get(base).json()["review"]["id"] == job["id"]
    with client.app.state.sessions.begin() as db:
        p = db.get(Project, pid)
        p.spec_analysis = dict(p.spec_analysis, started=0, status="running")
    assert client.get(url).json()["status"] == "failed"
    assert client.post(url, json=payload).status_code == 202
    login(client, "other@example.com")
    assert client.get(url).status_code == 404
    assert client.post(url, json=payload).status_code == 404


def test_prompt_review_applies_master_only_spec(context, monkeypatch):
    from uuid import uuid4
    from backend.domain.spec_review import fingerprint

    client, (pid, _, _, _) = context
    login(client, "owner@example.com")
    entries = [("backend/app.py", "class Product: pass")]

    async def current(*args):
        return entries

    monkeypatch.setattr("backend.api.spec_review.current_code", current)
    review_id = str(uuid4())
    master = {"kind": "master", "name": "商品", "fields": [{"name": "名称"}]}
    with client.app.state.sessions.begin() as db:
        project = db.get(Project, pid)
        project.creation_profile = {"mode": "prompt", "app_pattern": "data_management"}
        project.generation_prompt = "商品マスターを管理する"
        project.spec_review = {
            "id": review_id, "tenant": project.tenant_id, "revision": 1, "status": "pending",
            "hash": fingerprint(entries), "changes": [
                {"kind": "spec_markdown", "before": None, "after": "## 商品仕様"},
                {"kind": "table", "before": None, "after": master},
            ],
        }
    result = client.post(f"/api/projects/{pid}/spec/apply",
                         json={"revision": 1, "review_id": review_id, "selected": [0, 1]})
    assert result.status_code == 200, result.text
    with client.app.state.sessions() as db:
        project = db.get(Project, pid)
        assert project.spec_markdown == "## 商品仕様"
        assert project.fields == []
        assert [(t["kind"], t["name"]) for t in project.tables] == [("master", "商品")]
