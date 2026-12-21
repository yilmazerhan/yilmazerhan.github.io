"""Register the 'releases' and 'responsibility' permission modules

Revision ID: 0041_perm_releases_resp
Revises: 0040_monitoring
Create Date: 2026-12-21 00:00:00.000000

0034_responsibility and 0035_releases added the modules to ROLE_DEFAULTS and
the permission matrix but never to the permission_module enum, so saving an
override for either one failed with a 500.
"""
from alembic import op

revision = '0041_perm_releases_resp'
down_revision = '0040_monitoring'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TYPE permission_module ADD VALUE IF NOT EXISTS 'releases'")
    op.execute("ALTER TYPE permission_module ADD VALUE IF NOT EXISTS 'responsibility'")


def downgrade() -> None:
    # Postgres cannot drop an enum value, and an unused value is harmless.
    pass
