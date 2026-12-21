"""Create independent servers; archive V1 without an inventory FK."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
revision = '0037_monitoring_standalone'
down_revision = '0036_monitoring'
branch_labels = None
depends_on = None

def upgrade():
    # Existing V1 rows are preserved, never imported or queried by V2.
    op.drop_constraint('monitoring_targets_inventory_id_fkey', 'monitoring_targets', type_='foreignkey')
    op.rename_table('monitoring_targets', 'monitoring_v1_archive')
    op.create_table('monitoring_servers',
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

def downgrade():
    # Never silently discard V2 records. Backup/export and remove explicitly first.
    if op.get_bind().execute(sa.text('SELECT EXISTS (SELECT 1 FROM monitoring_servers)')).scalar():
        raise RuntimeError('V2 contains records; back up and explicitly remove them before downgrade.')
    op.drop_table('monitoring_servers')
    op.rename_table('monitoring_v1_archive', 'monitoring_targets')
    op.create_foreign_key('monitoring_targets_inventory_id_fkey', 'monitoring_targets', 'inventory_items', ['inventory_id'], ['id'], ondelete='CASCADE')
