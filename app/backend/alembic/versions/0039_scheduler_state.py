"""Per-task e-mail dedup; one active SSL certificate / SMTP / Jira config

Revision ID: 0039_scheduler_state
Revises: 0038_status_checks
Create Date: 2026-11-08 00:00:00.000003
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0039_scheduler_state'
down_revision = '0038_status_checks'
branch_labels = None
depends_on = None

# (table, order column for "newest") — exactly one row may be active.
SINGLE_ACTIVE = [
    ("ssl_certificates", "created_at"),
    ("smtp_configs", "updated_at"),
    ("jira_configs", "updated_at"),
]


def upgrade() -> None:
    op.add_column(
        'email_logs',
        sa.Column('task_id', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('tasks.id', ondelete='SET NULL'), nullable=True),
    )
    op.create_index('ix_email_logs_task_id', 'email_logs', ['task_id'])

    for table, order_col in SINGLE_ACTIVE:
        # Keep only the newest active row active, so the index can be created
        # even where concurrent activations left several active.
        op.execute(f"""
            UPDATE "{table}" SET is_active = false
            WHERE is_active AND id <> (
                SELECT id FROM "{table}" WHERE is_active
                ORDER BY {order_col} DESC NULLS LAST, id DESC LIMIT 1
            )
        """)
        op.execute(f'CREATE UNIQUE INDEX "uq_{table}_one_active" ON "{table}" ((true)) WHERE is_active')


def downgrade() -> None:
    for table, _ in SINGLE_ACTIVE:
        op.execute(f'DROP INDEX IF EXISTS "uq_{table}_one_active"')
    op.drop_index('ix_email_logs_task_id', table_name='email_logs')
    op.drop_column('email_logs', 'task_id')
