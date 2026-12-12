"""Separate preview and publication database instances and selections."""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"


def upgrade():
    op.create_table("postgres_instances",
        sa.Column("id", sa.String(36), primary_key=True), sa.Column("name", sa.String(80), nullable=False),
        sa.Column("environment", sa.String(12), nullable=False), sa.Column("host", sa.String(253), nullable=False),
        sa.Column("address", sa.String(15), nullable=False), sa.Column("port", sa.Integer, nullable=False),
        sa.Column("admin_user", sa.String(63), nullable=False), sa.Column("password_encrypted", sa.Text, nullable=False),
        sa.UniqueConstraint("address", "port"), sa.UniqueConstraint("host", "port"))
    op.create_table("project_databases",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("instance_id", sa.String(36), sa.ForeignKey("postgres_instances.id"), nullable=False),
        sa.Column("name", sa.String(63), nullable=False), sa.Column("password_encrypted", sa.Text, nullable=False),
        sa.UniqueConstraint("project_id", "instance_id"), sa.UniqueConstraint("instance_id", "name"))
    op.create_table("project_database_selections",
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("environment", sa.String(12), primary_key=True),
        sa.Column("active_id", sa.String(36), sa.ForeignKey("project_databases.id", ondelete="CASCADE")),
        sa.Column("prepared_id", sa.String(36), sa.ForeignKey("project_databases.id", ondelete="CASCADE")),
        sa.Column("pending", sa.Boolean, nullable=False))


def downgrade():
    op.drop_table("project_database_selections")
    op.drop_table("project_databases")
    op.drop_table("postgres_instances")
