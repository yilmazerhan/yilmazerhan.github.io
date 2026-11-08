"""Separate activation links from password-reset links

Revision ID: 0037_token_purpose
Revises: 0036_oauth_mcp
Create Date: 2026-11-08 00:00:00.000001
"""
from alembic import op
import sqlalchemy as sa

revision = '0037_token_purpose'
down_revision = '0036_oauth_mcp'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        'password_reset_tokens',
        sa.Column('purpose', sa.String(20), nullable=False, server_default='reset'),
    )
    # Existing rows carry no purpose. Activation links live 48 h and reset links
    # 1 h, so the issued lifetime tells them apart; outstanding activation links
    # keep working after the upgrade.
    op.execute(
        "UPDATE password_reset_tokens SET purpose = 'activation' "
        "WHERE expires_at - created_at > interval '2 hours'"
    )
    op.create_check_constraint(
        'ck_password_reset_tokens_purpose', 'password_reset_tokens',
        "purpose IN ('activation', 'reset')",
    )


def downgrade() -> None:
    op.drop_constraint('ck_password_reset_tokens_purpose', 'password_reset_tokens', type_='check')
    op.drop_column('password_reset_tokens', 'purpose')
