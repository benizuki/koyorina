"""Persist the latest verification results for each generation."""
from alembic import op
import sqlalchemy as sa

revision = "0013"
down_revision = "0012"


def upgrade():
    op.add_column("generation_jobs", sa.Column("checks", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("generation_jobs", "checks")
