"""Track storage class and warning budgets for claims that cannot be expanded."""
from alembic import op
import sqlalchemy as sa

revision = "0014"
down_revision = "0013"


def upgrade():
    op.add_column("storage_usage_snapshots", sa.Column("storage_class", sa.String(253)))
    op.add_column("storage_usage_snapshots", sa.Column("budget_bytes", sa.BigInteger()))


def downgrade():
    op.drop_column("storage_usage_snapshots", "budget_bytes")
    op.drop_column("storage_usage_snapshots", "storage_class")
