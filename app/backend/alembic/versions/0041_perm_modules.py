"""Register the releases and responsibility permission modules

Revision ID: 0041_perm_modules
Revises: 0040_monitoring
Create Date: 2026-12-21 00:00:00.000000

Both modules were in ROLE_DEFAULTS and the Permissions page but never in the
permission_module enum, so saving a per-user override for them failed.
"""
from alembic import op

revision = '0041_perm_modules'
down_revision = '0040_monitoring'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TYPE permission_module ADD VALUE IF NOT EXISTS 'releases'")
    op.execute("ALTER TYPE permission_module ADD VALUE IF NOT EXISTS 'responsibility'")


def downgrade() -> None:
    # Postgres cannot drop a value from an enum; the values stay.
    pass
