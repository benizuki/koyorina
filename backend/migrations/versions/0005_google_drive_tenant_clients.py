"""Google Drive broker: per-tenant OAuth clients, and one grant per user and client."""
from alembic import op
import sqlalchemy as sa
revision = '0005'
down_revision = '0004'
TABLE = 'google_drive_grants'


def primary_key(bind):
    # 名前を決め打ちせず、いま付いている主キーの名前を使う（PostgreSQL では google_drive_grants_pkey）。
    return sa.inspect(bind).get_pk_constraint(TABLE)['name'] or TABLE + '_pkey'


def upgrade():
    with op.batch_alter_table('tenant_google_drive_settings') as batch:
        # テナント自身のOAuthクライアント。使わないときは空。
        batch.add_column(sa.Column('own_client', sa.Boolean, nullable=False, server_default=sa.false()))
        batch.add_column(sa.Column('client_id', sa.String(120), nullable=False, server_default=''))
        batch.add_column(sa.Column('client_secret_encrypted', sa.Text, nullable=True))
        batch.add_column(sa.Column('picker_api_key', sa.String(120), nullable=False, server_default=''))
        batch.add_column(sa.Column('project_number', sa.String(20), nullable=False, server_default=''))
    # 利用者×OAuthクライアントで1行。テナントごとにクライアントが違っても、別の同意を上書きしない。
    op.drop_constraint(primary_key(op.get_bind()), TABLE, type_='primary')
    op.create_primary_key(TABLE + '_pkey', TABLE, ['user_id', 'client_id'])


def downgrade():
    # 1人に複数の同意があると元の主キーへ戻せない。新しいものだけを残す。
    op.execute("DELETE FROM google_drive_grants a USING google_drive_grants b "
               "WHERE a.user_id = b.user_id AND (a.created_at, a.client_id) < (b.created_at, b.client_id)")
    op.drop_constraint(primary_key(op.get_bind()), TABLE, type_='primary')
    op.create_primary_key(TABLE + '_pkey', TABLE, ['user_id'])
    with op.batch_alter_table('tenant_google_drive_settings') as batch:
        for name in ('project_number', 'picker_api_key', 'client_secret_encrypted', 'client_id', 'own_client'):
            batch.drop_column(name)
