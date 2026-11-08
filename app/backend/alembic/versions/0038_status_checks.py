"""CHECK constraints for work-item status columns

Revision ID: 0038_status_checks
Revises: 0037_token_purpose
Create Date: 2026-11-08 00:00:00.000002

The application validates these values, but nothing stopped another code path
(or a manual UPDATE) from storing an arbitrary string. The constraints are added
NOT VALID: Postgres enforces them for every new or changed row without checking
existing ones, so an old out-of-range value cannot fail the upgrade; such a row
must be given a valid value the next time it is edited.
"""
from alembic import op

revision = '0038_status_checks'
down_revision = '0037_token_purpose'
branch_labels = None
depends_on = None

CHECKS = [
    ("ck_leave_requests_status", "leave_requests",
     "status IN ('pending', 'approved', 'rejected', 'cancelled')"),
    ("ck_customer_patches_status", "customer_patches",
     "status IN ('planned', 'applied', 'failed', 'rolled_back')"),
    ("ck_team_tasks_status", "team_tasks",
     "status IN ('pending', 'in_progress', 'done')"),
    ("ck_release_phases_status", "release_phases",
     "status IN ('completed', 'on_track', 'at_risk', 'high_risk', 'not_started')"),
    ("ck_release_milestones_type", "release_milestones",
     "type IN ('internal_control', 'internal_acceptance', 'general_available')"),
]


def upgrade() -> None:
    for name, table, condition in CHECKS:
        op.execute(f'ALTER TABLE "{table}" ADD CONSTRAINT "{name}" CHECK ({condition}) NOT VALID')


def downgrade() -> None:
    for name, table, _ in CHECKS:
        op.drop_constraint(name, table, type_='check')
