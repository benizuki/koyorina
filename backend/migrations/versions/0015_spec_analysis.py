"""Keep the latest specification analysis progress across API replicas."""
from alembic import op
import sqlalchemy as sa

revision = "0015"
down_revision = "0014"


def upgrade():
    op.add_column("projects", sa.Column("spec_analysis", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("projects", "spec_analysis")
