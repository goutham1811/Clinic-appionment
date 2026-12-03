"""Reschedules: count how often an appointment has been moved (plan sections 9.3 and A10).

The backend refuses a reschedule once ``reschedule_count`` reaches the ``max_reschedules`` policy
(2 by default). The count goes up only when a confirmed reschedule has been applied.

Revision ID: 0009
Revises: 0008
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE appointments "
        "ADD COLUMN reschedule_count integer NOT NULL DEFAULT 0 CHECK (reschedule_count >= 0)"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE appointments DROP COLUMN reschedule_count")
