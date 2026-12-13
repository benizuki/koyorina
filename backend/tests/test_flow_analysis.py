import json

import pytest

from backend.domain.flow_analysis import FlowAnswer, organize, prepare
from backend.domain.source_flow import source_flow
from backend.tests.test_admin_project_view import context, login

SCREEN = """<button @click="saveLotStatus">保存</button>
async function saveLotStatus() {
  const lot = lotStatusTarget.value
  if (await change('/' + lot.id + '/status', 'PUT', { status })) {
    lotStatusTarget.value = null
  }
}
async function change(path: string, method: string, body: object) {
  const password = "do-not-send"
  return fetch('/api/lots' + path, { method, body })
}"""
SERVER = """@app.put('/api/lots/{lot_id}/status')
def update_status(lot_id: int):
    return save(lot_id)"""
ENTRIES = [("frontend/src/ProductionPlanning.vue", SCREEN), ("backend/main.py", SERVER)]
ANSWER = dict(summary="ロットの状態を保存します。", client=[
    dict(id=0, line=4, detail="選んだロットを渡します。"),
    dict(id=1, line=10, detail="更新を依頼します。")], server=0,
    reason="更新方法とパスが一致します。", response="保存結果を返します。")


def test_shared_request_function():
    snapshot = source_flow(ENTRIES)
    flow, = snapshot["flows"]
    assert flow["link"]["method"] == "PUT"
    assert flow["steps"][flow["link"]["receive"]]["path"] == "backend/main.py"
    assert flow["steps"][flow["link"]["send"]]["start"] == 10


def test_analyze_indirect_call_and_validate_evidence():
    entries = [(ENTRIES[0][0], SCREEN.replace("'/api/lots' + path", "base + path")), ENTRIES[1]]
    snapshot = source_flow(entries)
    assert "link" not in snapshot["flows"][0]
    text, evidence = prepare(snapshot, 0)
    assert "do-not-send" not in text
    assert json.loads(text)["client"][0]["calls"] == [1]
    result = organize(snapshot, 0, evidence, FlowAnswer(**ANSWER))
    assert result["link"]["method"] == "PUT"
    assert result["steps"][result["link"]["send"]]["start"] == 10
    assert result["steps"][result["link"]["receive"]]["path"] == "backend/main.py"
    for invalid in [dict(server=1), dict(client=[dict(id=0, line=999, detail="bad")]),
                    dict(client=[dict(id=1, line=10, detail="bad")])]:
        with pytest.raises(ValueError):
            organize(snapshot, 0, evidence, FlowAnswer(**{**ANSWER, **invalid}))


def test_flow_permissions_and_snapshot(context, monkeypatch):
    client, (pid, _, _, _) = context
    base = f"/api/projects/{pid}"
    calls = []

    async def entries(*args):
        return ENTRIES

    async def reply(settings, uid, method, path, body, **kwargs):
        assert body["flow"] and "do-not-send" not in body["context"]
        calls.append(body["provider"])
        return ANSWER

    monkeypatch.setattr("backend.api.generation.current_code", entries)
    monkeypatch.setattr("backend.api.spec_review.current_code", entries)
    monkeypatch.setattr("backend.api.spec_review.check_provider", lambda *args: None)
    monkeypatch.setattr("backend.api.spec_review.controller", reply)
    login(client, "owner@example.com")
    snapshot = client.get(base+"/files/flow").json()
    payload = dict(revision=1, feature=0, hash=snapshot["hash"])
    assert client.post(base+"/spec/flow", json={**payload, "hash": "0"*64}).status_code == 409
    response = client.post(base+"/spec/flow", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["flow"]["summary"] == ANSWER["summary"]
    login(client, "other@example.com")
    assert client.post(base+"/spec/flow", json=payload).status_code == 404
    assert calls == ["gemini"]


def test_worker_routes_flow_schema(tmp_path, monkeypatch):
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from backend.worker.agent import create_agent
    from backend.tests.test_codex_generation import settings

    cfg = settings(tmp_path)

    async def reply(agent, provider, schema, instruction, contents, *, model):
        assert schema is FlowAnswer
        return schema(**ANSWER)

    monkeypatch.setattr("backend.worker.agent.structured_reply", reply)
    with TestClient(create_agent(cfg)) as client:
        response = client.post(f"/projects/{uuid4()}/analyze-sources",
            headers={"Authorization": "Bearer " + cfg.token.get_secret_value()},
            json={"flow": True, "provider": "codex", "context": "{}"})
        assert response.json() == ANSWER


def test_project_structure_cached_and_invalidated(context, monkeypatch):
    from backend.core.db import Project
    from backend.api import project_structure

    client, (pid, _, _, _) = context
    base = f"/api/projects/{pid}"
    entries = ENTRIES + [("backend/report.py", '@app.get("/report")\ndef report():\n    return 1')]
    calls = []

    async def current(*args):
        return list(entries)

    async def choices(*args):
        return {"models": ["chosen", "other"], "preparing": False}

    async def reply(settings, uid, method, path, body, **kwargs):
        calls.append(body)
        return dict(flows=[dict(ANSWER, title="ロットを更新", feature=0),
                           dict(ANSWER, title="レポートを取得", feature=1, client=[], server=1)])

    monkeypatch.setattr("backend.api.generation.current_code", current)
    monkeypatch.setattr("backend.api.spec_review.current_code", current)
    monkeypatch.setattr(project_structure, "model_choices", choices)
    monkeypatch.setattr(project_structure, "check_provider", lambda *args: None)
    monkeypatch.setattr(project_structure, "controller", reply)
    login(client, "owner@example.com")
    snapshot = client.get(base+"/files/flow").json()
    payload = dict(revision=1, hash=snapshot["hash"], provider="claude", model="chosen")
    assert client.post(base+"/structure", json=payload).status_code == 202
    job = client.get(base+"/structure").json()["job"]
    assert job["status"] == "done", job
    assert job["completed"] == job["total"] == 1
    assert len(calls) == 1 and calls[0]["structure"]
    assert calls[0]["provider"] == "claude" and calls[0]["model"] == "chosen"
    assert "do-not-send" not in calls[0]["context"]
    assert len(json.loads(calls[0]["context"])["features"]) == 2
    with client.app.state.sessions() as db:
        project = db.get(Project, pid)
        assert "sources" not in project.source_structure["snapshot"]
        assert "do-not-send" not in json.dumps(project.source_structure)
        assert project.spec_review is None
    with monkeypatch.context() as patch:
        patch.setattr("backend.api.generation.source_flow", lambda *_: pytest.fail("unexpected rebuild"))
        result = client.get(base+"/files/flow").json()
        assert result["sources"] == snapshot["sources"]
        assert result["structure"]["analyses"]["1"]["title"] == "レポートを取得"
        assert result["structure"]["analyses"]["0"]["link"]["method"] == "PUT"
    assert client.post(base+"/structure", json={**payload, "model": "unknown"}).status_code == 202
    assert client.get(base+"/structure").json()["job"]["status"] == "failed"
    assert client.get(base+"/files/flow").json()["structure"] == result["structure"]
    entries.append(("frontend/extra.ts", "const updated = true"))
    stale = client.get(base+"/files/flow").json()
    assert stale["stale"] and "structure" not in stale
    assert stale["previous"] == {"provider": "claude", "model": "chosen"}
    updated = dict(payload, provider="gemini", model="other", hash=stale["hash"])
    assert client.post(base+"/structure", json=updated).status_code == 202
    assert calls[-1]["provider"] == "gemini" and calls[-1]["model"] == "other"
    refreshed = client.get(base+"/files/flow").json()["structure"]
    assert refreshed["provider"] == "gemini" and refreshed["model"] == "other"
    login(client, "other@example.com")
    assert client.post(base+"/structure", json=payload).status_code == 404
    assert client.get(base+"/structure").status_code == 404
    assert len(calls) == 2


def test_structure_batches_and_server_only():
    from backend.domain.flow_analysis import structure_batches
    code = "\n".join(f'@app.get("/api/{n}")\ndef get_{n}(): return {n}' for n in range(17))
    batches = list(structure_batches(source_flow([("backend/routes.py", code)])))
    assert [len(evidence) for _, evidence in batches] == [8, 8, 1]
    assert json.loads(batches[-1][0])["features"][0]["known"] == 16


def test_structure_migration():
    from importlib import import_module
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine
    migration = import_module("backend.migrations.versions.0016_project_structure")
    with create_engine("sqlite://").begin() as conn:
        conn.exec_driver_sql("CREATE TABLE projects (id VARCHAR(36) PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO projects (id) VALUES ('original')")
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            assert conn.exec_driver_sql("SELECT * FROM projects").one() == ("original", None, None)
            migration.downgrade()
            assert conn.exec_driver_sql("SELECT * FROM projects").one() == ("original",)


def test_worker_selects_structure_model(tmp_path, monkeypatch):
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from backend.worker.agent import create_agent
    from backend.tests.test_codex_generation import settings
    from backend.domain.flow_analysis import StructureAnswer

    cfg = settings(tmp_path)

    async def reply(agent, provider, schema, instruction, contents, *, model):
        assert schema is StructureAnswer and provider == "codex" and model == "chosen"
        return schema(flows=[dict(ANSWER, feature=0, title="更新")])

    monkeypatch.setattr("backend.worker.agent.structured_reply", reply)
    with TestClient(create_agent(cfg)) as client:
        response = client.post(f"/projects/{uuid4()}/analyze-sources",
            headers={"Authorization": "Bearer " + cfg.token.get_secret_value()},
            json={"structure": True, "provider": "codex", "model": "chosen", "context": "{}"})
        assert response.json()["model"] == "chosen"
        assert response.json()["flows"][0]["title"] == "更新"


def test_shared_api_keeps_each_screens_response_separate():
    from backend.domain.flow_analysis import StructureAnswer, organize_batch, structure_batches
    from backend.domain.source_response import server_steps

    vue = """<template><v-select :items="equipments" /></template>
<script setup lang="ts">
onMounted(load)
async function load() {
  const data = await readEquipment()
  equipments.value = data.items
}
async function readEquipment() {
  return request(base + '/equipments')
}
</script>"""
    paths = ["frontend/src/Dashboard.vue", "frontend/src/Equipment.vue"]
    server = "backend/api/dashboard_api.py"
    snapshot = source_flow([(path, vue) for path in paths] + [
        (server, '@router.get("/equipments")\ndef equipments():\n    return {"items": []}')])
    _, evidence = next(structure_batches(snapshot))
    answer = StructureAnswer(flows=[
        dict(feature=i, title=title, summary="設備一覧を取得します。", server=0,
             reason="設備一覧の呼び出しを確認しました。", response="設備を選択肢に表示します。",
             client=[dict(id=0, line=5, detail="呼び出し"), dict(id=1, line=9, detail="送信")])
        for i, title in enumerate(["ダッシュボードの表示", "設備画面の表示"])
    ])
    results = organize_batch(snapshot, evidence, answer)
    for i, path in enumerate(paths):
        flow = results[str(i)]
        assert {s["path"] for s in server_steps(flow, flow["link"]["receive"])} == {server}
        response = flow["steps"][flow["link"]["resume"]:]
        assert {s["path"] for s in response} == {path}
        assert response[-1]["title"] == "画面に反映する"


def test_individual_structure_from_api_merges_and_survives_full_run(context, monkeypatch):
    from backend.api import project_structure

    client, (pid, _, _, _) = context
    base = f"/api/projects/{pid}"
    vue = """<button @click="load">画像</button>
async function load() {
  const data = await request(base + '/images')
  images.value = data.items
}"""
    api = """from backend.search import query_images
@app.get("/images")
def images():
    return query_images()
@app.get("/report")
def report():
    return 12"""
    entries = [("frontend/src/Main.vue", vue), ("backend/api.py", api),
               ("backend/search.py", 'def query_images():\n    password = "do-not-send"\n    return []')]
    calls = []

    async def current(*args):
        return entries

    async def choices(*args):
        return {"models": ["chosen"], "efforts": {"chosen": ["medium", "low"]}, "preparing": False}

    async def reply(settings, uid, method, path, body, **kwargs):
        calls.append(body)
        data = json.loads(body["context"])
        assert "do-not-send" not in body["context"]
        if data.get("focus") == 1:
            assert {f["feature"] for f in data["features"]} == {0, 1}
            assert len(data["servers"]) == 1
            assert "def query_images" in data["servers"][0]["helpers"][0]
            return dict(flows=[
                dict(ANSWER, feature=1, title="画像API", client=[]),
                dict(ANSWER, feature=0, title="画像を取得", client=[dict(id=0, line=3, detail="送信")]),
                dict(ANSWER, feature=2, title="対象外", server=0, client=[])])
        if data.get("focus") == 0:
            assert [f["feature"] for f in data["features"]] == [0]
            assert data["features"][0]["previous"] == 0
            return dict(flows=[dict(ANSWER, feature=0, title="未特定", server=-1,
                                    client=[dict(id=0, line=3, detail="送信")])])
        return dict(flows=[dict(ANSWER, feature=2, title="レポート", server=1, client=[]),
                           dict(ANSWER, feature=0, title="不明", server=-1,
                                client=[dict(id=0, line=3, detail="送信")])])

    monkeypatch.setattr("backend.api.generation.current_code", current)
    monkeypatch.setattr("backend.api.spec_review.current_code", current)
    monkeypatch.setattr(project_structure, "model_choices", choices)
    monkeypatch.setattr(project_structure, "check_provider", lambda *args: None)
    monkeypatch.setattr(project_structure, "controller", reply)
    login(client, "owner@example.com")
    snapshot = client.get(base+"/files/flow").json()
    payload = dict(revision=1, hash=snapshot["hash"], provider="claude", model="chosen")

    def analyze(**extra):
        assert client.post(base+"/structure", json={**payload, **extra}).status_code == 202
        return client.get(base+"/structure").json()["job"]

    assert analyze()["status"] == "done"
    assert analyze(feature=1, provider="gemini", effort="unsupported")["status"] == "failed"
    assert analyze(feature=1, provider="gemini", effort="medium")["status"] == "done"
    assert calls[-1]["effort"] == "medium"
    saved = client.get(base+"/files/flow").json()["structure"]
    assert saved["feature"] == 1
    assert saved["analyses"]["2"]["title"] == "レポート"
    linked = saved["analyses"]["0"]
    assert linked["individual"]["provider"] == "gemini"
    assert linked["individual"]["model"] == "chosen"
    assert saved["effort"] == linked["individual"]["effort"] == "medium"
    assert linked["link"]["url"] == "/images"
    assert analyze(feature=0)["status"] == "failed"
    assert client.get(base+"/files/flow").json()["structure"] == saved
    assert analyze(effort="low")["status"] == "done"
    assert calls[-1]["effort"] == "low"
    assert client.get(base+"/files/flow").json()["structure"]["analyses"]["0"] == linked
    assert analyze(feature=100)["status"] == "failed"
    assert len(calls) == 4
    entries.append(("frontend/new.ts", "const changed = true"))
    assert analyze(feature=1)["status"] == "failed"
    assert len(calls) == 4


def test_individual_context_prioritizes_referenced_routes_only():
    from backend.domain.flow_analysis import structure_batches

    vue = """<button @click="load">検索</button>
const base = '/api/equipments'
const other = '/unrelated'
async function load() {
  const data = await request(base)
}"""
    server = """@app.get("/reports")
def reports(): return []
@app.get("/api/equipments")
def equipments(): return []"""
    snapshot = source_flow([("frontend/Page.vue", vue), ("backend/main.py", server)])
    for focus in (0, 2):
        (text, evidence), = structure_batches(snapshot, focus)
        data = json.loads(text)
        assert data["focus"] == focus
        assert data["servers"][0]["endpoint"] == "GET /api/equipments"
        assert "/unrelated" not in text
        assert 0 in evidence
        assert next(f for f in data["features"] if f["feature"] == 0)["client"][0]["paths"]
