"""Booking confirmation: the 24-hour reminder it schedules (plan sections 9.2 and 9.9).

Confirming a booking records one ``reminder_24h`` row in ``notifications`` with status
``scheduled``, tied to the appointment and carrying the time it is due. The row lives in
PostgreSQL, so a worker or Redis restart loses nothing. Sending it (with consent) and
cancelling it with the appointment belong to the reminder job.

Revision ID: 0007
Revises: 0006
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

SCHEMA = """
ALTER TABLE notifications
    ADD COLUMN appointment_id bigint REFERENCES appointments (id) ON DELETE CASCADE,
    ADD COLUMN due_at timestamptz;
-- The reminder job looks for scheduled rows that have come due.
CREATE INDEX notifications_due_idx ON notifications (due_at) WHERE status = 'scheduled';
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    op.execute("DROP INDEX notifications_due_idx")
    op.execute("ALTER TABLE notifications DROP COLUMN due_at, DROP COLUMN appointment_id")
