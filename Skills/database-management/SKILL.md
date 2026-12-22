---
name: database-management
description: SQLiteとPostgreSQLを利用するアプリの新規作成、スキーマ更新、マスター登録時に必ず参照すること。
---

# データベース

- 新規アプリは sqlalchemy、alembic、psycopg[binary]、pytest を dependencies に含める。backend.core.koyorina_database の make_engine() でエンジンを作り、FastAPI の lifespan で initialize(engine) を一度実行する。初期マスターがある場合は initialize(engine, seed) に、SQLAlchemy Connection を受け取る冪等な関数を渡す。既存の業務データは上書きしない。
- backend/migrations/versions/ に実際のテーブル、制約、索引を作る Alembic リビジョンを必ず書く。初版は down_revision = None。以後は適用済みの版を残し、直前の head を親にする。両 DB に対応し、SQLite の列変更は batch_alter_table を使う。
- 接続先を変更したら新しい DB に同じ履歴を適用する。既存データのコピーは別作業。旧アプリの独自の履歴・初期化方式は尊重し、自動 stamp、履歴の再作成、DB の削除で不一致を隠さない。
- 同梱の backend/tests/test_koyorina_database.py を残し、一時 SQLite で空の状態から起動、再起動、データ保持をテストする。モデルのテーブル・列を変えたら同じ変更のリビジョンを必ず追加する（不足はこのテストが検出する）。PostgreSQL での実行有無は区別して報告する。
