"""Allow Kubernetes Service names in PostgreSQL endpoints."""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"


def upgrade():
    # SQLite does not enforce the declared VARCHAR length.
    if op.get_bind().dialect.name != "sqlite":
        op.alter_column("postgres_instances", "address", existing_type=sa.String(15), type_=sa.String(253))


def downgrade():
    if op.get_bind().execute(sa.text(
        "SELECT 1 FROM postgres_instances WHERE address LIKE '%.svc' LIMIT 1"
    )).scalar():
        raise RuntimeError("ダウングレード前にService名の接続先をIPv4に変更してください。")
    if op.get_bind().dialect.name != "sqlite":
        op.alter_column("postgres_instances", "address", existing_type=sa.String(253), type_=sa.String(15))
