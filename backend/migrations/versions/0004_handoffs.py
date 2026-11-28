"""Handoff backend: the ticket thread, queueing and patient silence (plan sections 6 and 8.6).

``handoffs.queued_for`` is when the desk next opens, set when a ticket is opened outside the
branch's staffed hours (D38); the 15-minute fallback counts from then. ``last_patient_activity_at``
is what the 24-hour auto-close measures (D32): a staff reply never moves it.

``handoff_messages`` is the staff and patient thread of one ticket. It holds free text, so it
follows the ``handoff_text`` retention class (90 days from ticket close) and goes when the ticket
does.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

SCHEMA = """
ALTER TABLE handoffs ADD COLUMN queued_for timestamptz;
ALTER TABLE handoffs ADD COLUMN last_patient_activity_at timestamptz NOT NULL DEFAULT now();
UPDATE handoffs SET last_patient_activity_at = opened_at;

CREATE TABLE handoff_messages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    handoff_id bigint NOT NULL REFERENCES handoffs (id) ON DELETE CASCADE,
    sender text NOT NULL CHECK (sender IN ('patient', 'staff')),
    staff_user_id bigint REFERENCES users (id),
    body text NOT NULL,
    created_at timestamptz NOT NULL,
    CHECK ((sender = 'staff') = (staff_user_id IS NOT NULL))
);
CREATE INDEX handoff_messages_thread_idx ON handoff_messages (handoff_id, id);
-- The auto-close job looks at open tickets by their last patient activity.
CREATE INDEX handoffs_silence_idx ON handoffs (last_patient_activity_at) WHERE status <> 'closed';
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    op.execute("DROP TABLE handoff_messages")
    op.execute("ALTER TABLE handoffs DROP COLUMN last_patient_activity_at")
    op.execute("ALTER TABLE handoffs DROP COLUMN queued_for")
