"""Let tenants opt into the shared generated-app Gemini settings."""
from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"


def upgrade():
    op.add_column("tenant_ai_settings", sa.Column("use_system", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("tenant_ai_settings", "use_system")
