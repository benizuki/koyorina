"""Track specification editions independently of draft saves."""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"


def upgrade():
    op.add_column("projects", sa.Column("spec_revision", sa.Integer, nullable=False, server_default="1"))
    # 承認・生成済みの案件は履歴にある版番号を維持する。初回承認前の下書きは第1版。
    op.execute("""
        UPDATE projects SET spec_revision = revision
        WHERE status = 'approved'
           OR EXISTS (SELECT 1 FROM audit_events
                      WHERE resource_id = projects.id AND action = 'spec.approved')
           OR EXISTS (SELECT 1 FROM generation_jobs WHERE project_id = projects.id)
    """)


def downgrade():
    op.drop_column("projects", "spec_revision")
