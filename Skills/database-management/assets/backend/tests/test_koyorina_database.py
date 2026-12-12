"""Apply every migration to an empty, temporary DB and check restart safety."""
from sqlalchemy import inspect

from backend.core.koyorina_database import initialize, make_engine


def test_schema_startup(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'test.db'}")
    for _ in range(2):
        engine = make_engine()
        try:
            initialize(engine)
            assert set(inspect(engine).get_table_names()) - {"alembic_version"}, "業務テーブルがありません。"
        finally:
            engine.dispose()
