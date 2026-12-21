import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.domain import generation_checks, security_review
from backend.domain.multi_model import SecurityReport
from backend.tests.test_codex_generation import BUNDLE, INPUT, settings
from backend.worker import specification_ai
from backend.worker.agent import Agent, GenerationFromSourceInput

SECURITY = {"provider": "gemini", "model": "gemini-2.5-pro"}
ISSUE = {"severity": "high", "category": "access_control", "file": "backend/main.py", "place": "GET /api/items/{id}",
         "problem": "所有者を確かめていません。", "impact": "他人のデータを読めます。", "fix": "所有者で絞り込みます。"}


def bundle(files):
    return SimpleNamespace(files=[SimpleNamespace(path=path, content=content) for path, content in files.items()])


def test_batches_cover_whole_files_and_list_the_rest():
    long = "".join(f"value_{i} = {i}\n" for i in range(400))
    groups, omitted = security_review.batches(bundle({
        "frontend/src/App.vue": "<template />", "backend/main.py": long, "backend/core/secrets.py": "A = 1",
        "backend/tests/test_main.py": "assert True", "README.md": "x"}), limit=2000, maximum=10)
    parts = [source for group in groups for source in group]
    assert "".join(p["content"] for p in parts if p["path"] == "backend/main.py").count("value_") == 400
    assert parts[0]["path"] == "backend/main.py" and parts[0]["lines"].startswith("1-")
    assert parts[-1]["path"] == "frontend/src/App.vue"
    assert all(sum(len(s["content"]) for s in group) <= 2000 for group in groups)
    assert omitted == ["backend/core/secrets.py"]
    # 上限を超えた分は黙って捨てず、読めなかったファイルとして返す。
    groups, omitted = security_review.batches(bundle({"backend/main.py": long}), limit=2000, maximum=1)
    assert len(groups) == 1 and omitted == ["backend/main.py"]


def test_findings_are_readable_and_never_carry_secrets():
    issue = security_review.Issue(**ISSUE | {"problem": "api_key=abcdef が埋め込まれています", "fix": "長" * 900})
    assert issue.place == "GET /api/items/:id"
    assert "abcdef" not in issue.model_dump_json() and len(issue.fix) == 400
    assert "重大度高" in issue.note()


def test_merge_orders_dedupes_and_reports_missing_parts():
    groups = [[{"path": "backend/main.py"}], [{"path": "frontend/src/App.vue"}]]
    reply = security_review.Reply(issues=[ISSUE | {"severity": "low", "problem": "軽微"}, ISSUE, ISSUE,
                                          ISSUE | {"file": "backend/unknown.py", "problem": "別件"}])
    audit = security_review.merged(groups, [reply, None], [])
    assert [i.severity for i in audit.issues] == ["high", "high", "low"]
    assert "backend/unknown.py" not in audit.model_dump_json()
    assert audit.files == 2 and audit.unreviewed == ["frontend/src/App.vue"]
    assert len(audit.notes()) == 2


def test_previous_history_is_still_readable():
    old = {"security_ai": {**SECURITY, "usage": {}, "findings": {"flags": ["data_scope"]}}}
    assert generation_checks.normalized(old)["security_ai"]["findings"]["flags"] == ["data_scope"]
    new = SecurityReport(**SECURITY, findings=security_review.Audit(issues=[ISSUE], files=1)).model_dump()
    assert generation_checks.normalized({"security_ai": new})["security_ai"] == new


class Busy(Exception):
    code = 503


@pytest.mark.parametrize("case", ["ok", "retry", "partial", "failed", "budget"])
def test_security_audit(tmp_path, monkeypatch, case):
    monkeypatch.setattr(specification_ai, "RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(security_review, "batches", lambda _: (
        [[{"path": f"backend/{i}.py", "content": "x"}] for i in range(3)], []))
    calls = []

    async def reply(agent, provider, schema, instruction, contents, *, model, usage, **kwargs):
        part = json.loads(contents)["part"]
        calls.append(part)
        usage["total_tokens"] = 10
        if case == "failed" or (case == "partial" and part == "2/3"):
            raise ValueError("invalid")
        if case == "retry" and calls.count(part) == 1:
            raise Busy
        return schema(issues=[ISSUE | {"file": "backend/0.py"}] if part == "1/3" else [])

    monkeypatch.setattr("backend.worker.agent.structured_reply", reply)
    extra = {"pricing": {"rates": {}, "budget": 1}} if case == "budget" else {}
    payload = GenerationFromSourceInput(job_id=uuid4(), project_id=uuid4(), specification=INPUT, generator="gemini",
                                        source_bundle=BUNDLE, security=SECURITY, **extra)
    messages = []
    progress = SimpleNamespace(record=lambda kind, text, **_: messages.append(text))

    async def run():
        agent = Agent(settings(tmp_path))
        try:
            return await agent.security_audit(payload, payload.source_bundle, progress,
                                              proceed=lambda usage: case != "budget")
        finally:
            await agent.close()

    report = asyncio.run(run())
    if case == "failed":
        assert report["findings"] is None and "完了できませんでした" in messages[-1]
        return
    audit = report["findings"]
    assert len(audit["issues"]) == 1 and audit["files"] == 3
    # 送り直した回の分も使用量に入れる。
    assert report["usage"]["total_tokens"] == {"retry": 60, "budget": 10}.get(case, 30)
    assert audit["unreviewed"] == {"partial": ["backend/1.py"], "budget": ["backend/1.py", "backend/2.py"]}.get(case, [])
    assert ("審査できていない" in messages[-1]) == bool(audit["unreviewed"])


def test_only_temporary_failures_are_retried():
    from backend.core.codex_bridge import CodexTransportClosed, CodexTurnFailed
    assert specification_ai.transient(Busy()) and specification_ai.transient(CodexTransportClosed("x"))
    assert specification_ai.transient(CodexTurnFailed({"error": "{'codexErrorInfo': 'serverOverloaded'}"}))
    for exc in (TimeoutError(), ValueError(), CodexTurnFailed({"error": "usageLimitExceeded"})):
        assert not specification_ai.transient(exc)
