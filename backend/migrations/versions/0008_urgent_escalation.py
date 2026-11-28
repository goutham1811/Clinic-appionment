"""Urgent ticket escalation (plan section 8.6, D52).

``urgent_escalated_at`` marks the one escalation event of a ticket: the alert to the branch
emergency contact goes out when it is first set and never again for repeat urgent messages.
``urgent_alert_status`` is 'pending' from the escalation commit until the alert is sent, then 'sent' or
'failed'. A failed alert, or one pending for too long (the process died before the status write),
is retried by the next urgent message: delivery is at-least-once.

``urgent_acknowledged_at`` is set when staff acknowledge the ticket. Until then an urgent ticket
cannot auto-close after 24 hours of patient silence. It holds no free text.

Revision ID: 0008
Revises: 0006
"""

from alembic import op

revision = "0008"
down_revision = "0006"
branch_labels = None
depends_on = None

SCHEMA = """
ALTER TABLE handoffs ADD COLUMN urgent_escalated_at timestamptz;
ALTER TABLE handoffs ADD COLUMN urgent_alert_status text
    CHECK (urgent_alert_status IN ('pending', 'sent', 'failed'));
ALTER TABLE handoffs ADD COLUMN urgent_acknowledged_at timestamptz;
ALTER TABLE handoffs ADD COLUMN urgent_acknowledged_by bigint REFERENCES users (id);
-- The staff queue lists open tickets with urgent ones first.
CREATE INDEX handoffs_queue_idx ON handoffs (branch_id, priority, opened_at)
    WHERE status <> 'closed';
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    op.execute("DROP INDEX handoffs_queue_idx")
    op.execute("ALTER TABLE handoffs DROP COLUMN urgent_acknowledged_by")
    op.execute("ALTER TABLE handoffs DROP COLUMN urgent_acknowledged_at")
    op.execute("ALTER TABLE handoffs DROP COLUMN urgent_alert_status")
    op.execute("ALTER TABLE handoffs DROP COLUMN urgent_escalated_at")
