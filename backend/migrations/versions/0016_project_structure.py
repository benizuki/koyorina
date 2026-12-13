"""Keep the last completed structure separate from in-progress work."""
from alembic import op
import sqlalchemy as sa

revision = "0016"
down_revision = "0015"


def upgrade():
    op.add_column("projects", sa.Column("source_structure", sa.JSON(), nullable=True))
    op.add_column("projects", sa.Column("structure_job", sa.JSON(), nullable=True))


def downgrade():
    op.drop_column("projects", "structure_job")
    op.drop_column("projects", "source_structure")
