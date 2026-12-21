"""Server monitoring: standalone monitored servers

Revision ID: 0040_monitoring
Revises: 0039_scheduler_state
Create Date: 2026-12-21 00:00:00.000000

Replaces the feature branch's 0036_monitoring / 0037_monitoring_standalone,
which both hung off 0035_releases (a second Alembic head next to
0036_oauth_mcp) and only existed to build and then archive a V1 table.
Also registers the 'monitoring' permission module.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0040_monitoring'
down_revision = '0039_scheduler_state'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Per-user overrides for the new permission module (Permissions page).
    op.execute("ALTER TYPE permission_module ADD VALUE IF NOT EXISTS 'monitoring'")
    op.create_table(
        'monitoring_servers',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('name', sa.String(255), nullable=False),
        sa.Column('owner', sa.String(255), nullable=False, server_default=''),
        sa.Column('group_name', sa.String(100), nullable=False, server_default=''),
        sa.Column('host', sa.String(255), nullable=False),
        sa.Column('port', sa.Integer(), nullable=False, server_default='22'),
        sa.Column('username', sa.String(255), nullable=False),
        sa.Column('password_encrypted', sa.Text()),
        sa.Column('host_key', sa.Text(), nullable=False, server_default=''),
        sa.Column('file_path', sa.String(512), nullable=False, server_default='/pam/gui/netright/netright.properties'),
        sa.Column('notes', sa.Text(), nullable=False, server_default=''),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('interval_minutes', sa.Integer(), nullable=False, server_default='5'),
        sa.Column('checked_at', sa.DateTime(timezone=True)),
        sa.Column('result', postgresql.JSONB()),
        sa.Column('changes', postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column('samples', postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )


def downgrade() -> None:
    # Never silently discard monitored servers and their stored credentials.
    if op.get_bind().execute(sa.text('SELECT EXISTS (SELECT 1 FROM monitoring_servers)')).scalar():
        raise RuntimeError('monitoring_servers has records; back them up and remove them before downgrading.')
    op.drop_table('monitoring_servers')
    # 'monitoring' stays in the permission_module enum: Postgres cannot drop an
    # enum value, and an unused value is harmless.
