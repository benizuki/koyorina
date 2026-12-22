"""Exercise trusted templates in isolation. Never import a generated user's application."""
import asyncio
import os
import runpy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from starlette.requests import Request

from backend.domain.generation import generation_files, generation_prompt, instruction_prompt
from backend.domain.projects import ProjectInput
from backend.tests.test_projects import INPUT


def spec(**kwargs):
    return ProjectInput.model_validate({**INPUT, **kwargs})


def templates(tmp_path, project):
    for name, content in generation_files(project).items():
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
    return tmp_path / "backend/core"


def test_modules_follow_features_and_runtime_settings():
    browser = spec(creation_profile={"app_pattern": "local_file_visualization", "work_category": "manufacturing",
                                     "app_type": "visualization", "goals": ["production_performance"]})
    assert "backend/core/koyorina_auth.py" in generation_files(browser)
    assert not any("migration" in f or "database" in f for f in generation_files(browser))
    request = "GoogleドライブのPDFをGeminiでOCR"
    disabled = spec(purpose=request)
    assert not any("drive" in f or "gemini" in f for f in generation_files(disabled))
    enabled = spec(purpose=request, google_drive={"available": True}, llm={"backend": "vertex"})
    files = generation_files(enabled)
    assert {"backend/core/koyorina_drive.py", "backend/core/koyorina_gemini.py",
            "frontend/src/components/DriveFileSelector.vue"} <= files.keys()
    assert "koyorina_gemini.generate" in generation_prompt(enabled)
    assert "llm.available = true" in instruction_prompt(request, enabled)
    assert generation_files(enabled, "表示の変更", existing=True) == {}
    assert set(generation_files(enabled, "Geminiの追加", existing=True)) == {"backend/core/koyorina_gemini.py"}


def test_forwarded_identity(tmp_path, monkeypatch):
    current = runpy.run_path(str(templates(tmp_path, spec()) / "koyorina_auth.py"))["current_user"]
    user_id = uuid4()
    request = Request({"type": "http", "headers": [(b"x-forge-auth", b"test"), (b"x-forge-user-admin", b"true"),
        (b"x-forge-user-id", str(user_id).encode()), (b"x-forge-user-email", b"user@example.org")]})
    for secret in ("", "other"):
        monkeypatch.setenv("APP_FORWARD_SECRET", secret)
        with pytest.raises(HTTPException) as exc:
            current(request)
        assert exc.value.status_code == 401
    monkeypatch.setenv("APP_FORWARD_SECRET", "test")
    assert current(request).id == user_id and current(request).admin


def test_gemini_is_lazy_and_validates_structured_output(tmp_path, monkeypatch):
    from google import genai
    from pydantic import BaseModel

    class Output(BaseModel):
        count: int

    project = spec(purpose="GeminiでOCR", llm={"backend": "vertex"})
    call = AsyncMock(return_value=SimpleNamespace(text='{"count": 2}'))
    clients = []

    def create():
        clients.append(1)
        return SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(generate_content=call)))

    monkeypatch.setattr(genai, "Client", create)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    module = runpy.run_path(str(templates(tmp_path, project) / "koyorina_gemini.py"))
    generate = module["generate"]
    with pytest.raises(module["GeminiUnavailable"]):
        asyncio.run(generate("test"))
    assert not clients
    monkeypatch.setenv("GEMINI_MODEL", "test-model")
    monkeypatch.setenv("GEMINI_THINKING_LEVEL", "LOW")
    assert asyncio.run(generate("test", schema=Output)).count == 2
    assert call.await_args.kwargs["model"] == "test-model"
    assert call.await_args.kwargs["config"].thinking_config.thinking_level == "LOW"
    call.return_value.text = "invalid"
    with pytest.raises(module["GeminiUnavailable"]):
        asyncio.run(generate("test", schema=Output))
    assert len(clients) == 1


@pytest.mark.parametrize("postgres", [False, True])
def test_migration_restart_and_upgrade(tmp_path, monkeypatch, postgres):
    if postgres:
        url = os.getenv("KOYORINA_TEST_DATABASE_URL")
        if not url:
            pytest.skip("KOYORINA_TEST_DATABASE_URL is not set")
        from sqlalchemy.engine import make_url
        assert make_url(url).host in {"localhost", "127.0.0.1"}
        monkeypatch.setenv("DATABASE_URL", url)
    else:
        monkeypatch.delenv("DATABASE_URL", raising=False)
    core = templates(tmp_path, spec())
    db = runpy.run_path(str(core / "koyorina_database.py"))
    engine = db["make_engine"]()
    versions = core.parent / "migrations/versions"
    versions.mkdir()
    with pytest.raises(RuntimeError, match="初期マイグレーション"):
        db["initialize"](engine)
    (versions / "first.py").write_text("""from alembic import op
revision = "first"
down_revision = None
def upgrade():
    op.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
""")
    schema = "app_test_" + uuid4().hex
    if postgres:
        with engine.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {schema}"))
            conn.execute(text(f"SET search_path TO {schema}"))
    try:
        def seed(conn):
            conn.execute(text("INSERT INTO items VALUES (1) ON CONFLICT DO NOTHING"))

        db["initialize"](engine, seed)
        db["initialize"](engine, seed)
        (versions / "second.py").write_text("""from alembic import op
revision = "second"
down_revision = "first"
def upgrade():
    op.execute("ALTER TABLE items ADD COLUMN name TEXT")
""")
        db["initialize"](engine)
        with engine.begin() as conn:
            assert conn.execute(text("SELECT id, name FROM items")).all() == [(1, None)]
            assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "second"
            conn.execute(text("UPDATE alembic_version SET version_num='missing'"))
        from alembic.util import CommandError
        with pytest.raises(CommandError, match="missing"):
            db["initialize"](engine)
    finally:
        if postgres:
            with engine.begin() as conn:
                conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        engine.dispose()


def test_codex_receives_only_platform_compatible_templates(tmp_path):
    from backend.domain.generation import install_generation_skills
    root = tmp_path / "skills"
    install_generation_skills(root)
    for name in ("webapp-scaffold", "webapp-auth-security", "fastapi-backend"):
        assert (root / name / "SKILL.md").is_file()
        assert not (root / name / "assets").exists()
    assert (root / "vue-vuetify-frontend/assets/package.json").is_file()
    assert (root / "database-management/assets/backend/migrations/env.py").is_file()


def test_schema_check_is_executable_and_missing_migrations_fail(tmp_path):
    import subprocess
    import sys
    from backend.domain.toolchain import missing_tooling, verification_steps

    core = templates(tmp_path, spec())
    assert any("pytest" in msg for msg in missing_tooling(tmp_path))
    executable = tmp_path / ".venv/bin/pytest"
    executable.parent.mkdir(parents=True)
    executable.touch()
    step = next(step for step in verification_steps(tmp_path) if step.argv[0].endswith("pytest"))

    def check():
        return subprocess.run([sys.executable, "-m", "pytest", *step.argv[1:]], cwd=tmp_path,
                              capture_output=True, text=True, timeout=30)

    failure = check()
    assert failure.returncode == 1 and "初期マイグレーション" in failure.stdout
    versions = core.parent / "migrations/versions"
    versions.mkdir()
    (versions / "initial.py").write_text("""from alembic import op
revision = 'initial'
down_revision = None
def upgrade():
    op.execute('CREATE TABLE items (id INTEGER PRIMARY KEY)')
""")
    result = check()
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("request_text, wanted", [
    ("AIで要約する機能を追加", True), ("問い合わせをAIに分類させて", True), ("AI要約を付けて", True),
    ("EMAILの一覧を追加", False), ("表示の変更", False)])
def test_ai_requests_written_in_japanese_get_the_gemini_module(request_text, wanted):
    enabled = spec(llm={"backend": "vertex"})
    files = generation_files(enabled, request_text, existing=True)
    assert ("backend/core/koyorina_gemini.py" in files) is wanted


def schema_check(root):
    import subprocess
    import sys
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "pythonpath=.",
                           "backend/tests/test_koyorina_database.py"], cwd=root, capture_output=True, text=True, timeout=60)


def test_a_model_change_without_a_migration_is_reported(tmp_path):
    core = templates(tmp_path, spec())
    (core.parent / "main.py").write_text("from backend import models\n")
    model = """from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
class Base(DeclarativeBase): pass
class Item(Base):
    __tablename__ = "items"
    id: Mapped[int] = mapped_column(primary_key=True)
"""
    (core.parent / "models.py").write_text(model)
    versions = core.parent / "migrations/versions"
    versions.mkdir()
    (versions / "first.py").write_text("""from alembic import op
revision = "first"
down_revision = None
def upgrade():
    op.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
""")
    assert schema_check(tmp_path).returncode == 0
    (core.parent / "models.py").write_text(model + """    note: Mapped[str]
class Tag(Base):
    __tablename__ = "tags"
    id: Mapped[int] = mapped_column(primary_key=True)
""")
    failure = schema_check(tmp_path)
    assert failure.returncode == 1 and "items.note" in failure.stdout and "tags" in failure.stdout
    (versions / "second.py").write_text("""from alembic import op
revision = "second"
down_revision = "first"
def upgrade():
    op.execute("ALTER TABLE items ADD COLUMN note TEXT")
    op.execute("CREATE TABLE tags (id INTEGER PRIMARY KEY)")
""")
    result = schema_check(tmp_path)
    assert result.returncode == 0, result.stdout


def test_only_the_untouched_old_schema_test_is_replaced(tmp_path, monkeypatch):
    from hashlib import sha256
    from backend.domain import generation
    target = tmp_path / generation.SCHEMA_TEST
    assert not generation.refresh_schema_test(tmp_path)
    target.parent.mkdir(parents=True)
    target.write_text("old")
    assert not generation.refresh_schema_test(tmp_path) and target.read_text() == "old"
    monkeypatch.setattr(generation, "SUPERSEDED_SCHEMA_TESTS", {sha256(b"old").hexdigest()})
    assert generation.refresh_schema_test(tmp_path)
    assert "test_models_match_migrations" in target.read_text()
    assert not generation.refresh_schema_test(tmp_path)
