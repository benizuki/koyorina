"""Google Drive broker: per-tenant enablement and per-user grants."""
from alembic import op
import sqlalchemy as sa
revision = '0004'
down_revision = '0003'


def upgrade():
    op.create_table('tenant_google_drive_settings',
        sa.Column('tenant_id', sa.String(36), sa.ForeignKey('tenants.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('enabled', sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False))
    op.create_table('google_drive_grants',
        sa.Column('user_id', sa.String(36), sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('client_id', sa.String(120), nullable=False),
        sa.Column('refresh_token_encrypted', sa.Text, nullable=False),
        sa.Column('scope', sa.String(500), nullable=False),
        sa.Column('google_subject', sa.String(64), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True))
    op.create_table('google_drive_selections',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('project_id', sa.String(36), sa.ForeignKey('projects.id', ondelete='CASCADE'), nullable=False),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('user_id', sa.String(36), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('file_id', sa.String(100), nullable=False),
        sa.Column('name', sa.String(300), nullable=False),
        sa.Column('mime_type', sa.String(150), nullable=False),
        sa.Column('is_folder', sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('deleted_at', sa.DateTime(timezone=True), nullable=True))
    op.create_index('ix_google_drive_selections_project_id', 'google_drive_selections', ['project_id'])
    op.create_index('ix_google_drive_selections_user_id', 'google_drive_selections', ['user_id'])


def downgrade():
    op.drop_table('google_drive_selections')
    op.drop_table('google_drive_grants')
    op.drop_table('tenant_google_drive_settings')
