"""Waitlist entries name a branch (plan sections 8.3 and 14 Phase 5).

A patient waits for a service at one branch, so a time freed at the other branch is not offered.
``doctor_id`` stays optional: "any doctor" at that branch. Existing rows (none are created before
this slice) keep a NULL branch, which matches every branch.

Revision ID: 0011
Revises: 0010
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE waitlist ADD COLUMN branch_id bigint REFERENCES branches (id)")
    op.execute(
        "CREATE INDEX waitlist_waiting_idx ON waitlist (service_id, window_start) "
        "WHERE status = 'waiting'"
    )


def downgrade() -> None:
    op.execute("DROP INDEX waitlist_waiting_idx")
    op.execute("ALTER TABLE waitlist DROP COLUMN branch_id")
