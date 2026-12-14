"""Allow PostgreSQL connections to request sslmode=prefer."""
from alembic import op
import sqlalchemy as sa

revision = "0017"
down_revision = "0016"


def upgrade():
    op.add_column("postgres_instances", sa.Column("tls_prefer", sa.Boolean(), nullable=False,
                                                   server_default=sa.false()))


def downgrade():
    op.drop_column("postgres_instances", "tls_prefer")
