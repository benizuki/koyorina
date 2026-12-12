"""Shared project identifier for build images and new databases."""
from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"


def upgrade():
    op.add_column("projects", sa.Column("app_slug", sa.String(32), nullable=True))
    op.add_column("projects", sa.Column("app_suffix", sa.String(6), nullable=True))
    op.create_index("ix_projects_app_suffix", "projects", ["app_suffix"], unique=True)


def downgrade():
    op.drop_index("ix_projects_app_suffix", table_name="projects")
    op.drop_column("projects", "app_suffix")
    op.drop_column("projects", "app_slug")
