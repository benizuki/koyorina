"""Keep TLS verification enabled by default for managed PostgreSQL instances."""
from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"


def upgrade():
    op.add_column("postgres_instances", sa.Column("tls_enabled", sa.Boolean(), nullable=False, server_default=sa.true()))


def downgrade():
    op.drop_column("postgres_instances", "tls_enabled")
