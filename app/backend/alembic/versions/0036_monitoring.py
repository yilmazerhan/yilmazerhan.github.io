"""Add isolated server monitoring state."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0036_monitoring'
down_revision = '0035_releases'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'monitoring_targets',
        sa.Column('inventory_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('inventory_items.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('host', sa.String(255)),
        sa.Column('port', sa.Integer()),
        sa.Column('username', sa.String(255)),
        sa.Column('password_encrypted', sa.Text()),
        sa.Column('host_key', sa.Text(), nullable=False, server_default=''),
        sa.Column('file_path', sa.String(512), nullable=False, server_default='/pam/gui/netright/netright.properties'),
        sa.Column('notes', sa.Text(), nullable=False, server_default=''),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('interval_minutes', sa.Integer(), nullable=False, server_default='5'),
        sa.Column('checked_at', sa.DateTime(timezone=True)),
        sa.Column('result', postgresql.JSONB()),
        sa.Column('changes', postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
    )


def downgrade():
    op.drop_table('monitoring_targets')
