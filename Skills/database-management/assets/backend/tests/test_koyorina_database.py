"""Apply every migration to an empty, temporary DB and check restart safety and model drift."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from sqlalchemy import inspect

from backend.core.koyorina_database import initialize, make_engine

ROOT = Path(__file__).resolve().parents[2]
# 別プロセスで読む。ここで import すると、他の試験が使う接続先まで一時DBに固定される。
DECLARED = """
import importlib, json, sys
from sqlalchemy import MetaData
importlib.import_module("backend.main")
tables = {}
for name, module in list(sys.modules.items()):
    if name.startswith("backend.") and module:
        for value in list(vars(module).values()):
            metadata = value if isinstance(value, MetaData) else (
                getattr(value, "metadata", None) if isinstance(value, type) else None)
            if isinstance(metadata, MetaData):
                for table in metadata.tables.values():
                    if not table.schema:
                        tables[table.name] = [column.name for column in table.columns]
print("\\nTABLES:" + json.dumps(tables))
"""


def test_schema_startup(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'test.db'}")
    for _ in range(2):
        engine = make_engine()
        try:
            initialize(engine)
            assert set(inspect(engine).get_table_names()) - {"alembic_version"}, "業務テーブルがありません。"
        finally:
            engine.dispose()


def test_models_match_migrations(tmp_path, monkeypatch):
    """モデルにあるテーブルと列が、マイグレーションだけで作られること。"""
    if not (ROOT / "backend/main.py").is_file():
        pytest.skip("backend/main.py がありません。")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+pysqlite:///{tmp_path / 'test.db'}")
    result = subprocess.run([sys.executable, "-c", DECLARED], cwd=ROOT, env=dict(os.environ),
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, "backend.main を読み込めません。\n" + result.stderr[-2000:]
    declared = json.loads(result.stdout.rsplit("TABLES:", 1)[1])
    engine = make_engine()
    try:
        initialize(engine)
        database = inspect(engine)
        existing = {name: {column["name"] for column in database.get_columns(name)}
                    for name in database.get_table_names()}
    finally:
        engine.dispose()
    missing = [name if name not in existing else f"{name}.{column}"
               for name, columns in declared.items()
               for column in (columns if name in existing else [""])
               if name not in existing or column not in existing[name]]
    assert not missing, ("マイグレーションにないテーブル・列: " + ", ".join(missing)
                         + "。適用済みの版は書き換えず、新しいリビジョンを追加してください。")
