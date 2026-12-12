"""生成アプリの起動時に、接続先ごとに同じ Alembic 履歴を適用する。"""
from collections.abc import Callable
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine, URL, make_url

BACKEND = Path(__file__).resolve().parents[1]


def make_engine() -> Engine:
    configured = os.getenv("DATABASE_URL")
    url = make_url(configured) if configured else URL.create(
        "sqlite+pysqlite", database=str(BACKEND / "data" / "app.db"))
    args = {}
    if url.get_backend_name() == "sqlite":
        args["check_same_thread"] = False
        if url.database and url.database != ":memory:" and not url.database.startswith("file:"):
            Path(url.database).parent.mkdir(parents=True, exist_ok=True)
    return create_engine(url, connect_args=args, pool_pre_ping=True, hide_parameters=True)


def initialize(engine: Engine, seed: Callable[[Connection], None] | None = None) -> None:
    config = Config()
    config.set_main_option("script_location", str(BACKEND / "migrations").replace("%", "%%"))
    if not ScriptDirectory.from_config(config).get_current_head():
        raise RuntimeError("DBの初期マイグレーションがありません。")
    with engine.begin() as connection:
        if engine.dialect.name == "postgresql":
            connection.execute(text("SELECT pg_advisory_xact_lock(1532768441)"))
        elif engine.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        if seed:
            seed(connection)
