"""Markdown specifications, code reviews and revision history."""
from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"


def upgrade():
    op.add_column("projects", sa.Column("spec_markdown", sa.Text(), nullable=True))
    op.add_column("projects", sa.Column("spec_review", sa.JSON(), nullable=True))
    op.create_table("spec_versions",
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("revision", sa.Integer(), primary_key=True),
        sa.Column("spec_revision", sa.Integer(), nullable=False),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("snapshot", sa.JSON(), nullable=False))


def downgrade():
    op.drop_table("spec_versions")
    op.drop_column("projects", "spec_review")
    op.drop_column("projects", "spec_markdown")
