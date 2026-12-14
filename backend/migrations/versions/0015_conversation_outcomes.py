"""conversation_outcomes: one row per patient session for the containment rate (issue #52).

Revision ID: 0015
Revises: 0014

A conversation is one patient session (D37): a returning patient on a later day starts a new one.
The row says only which branch, whether the session was verified, the goal it reached (a
confirmed booking, reschedule or cancellation, or a completed FAQ answer) and the kind of handoff
it opened. ``session_hash`` is the same short hash ``agent_runs`` uses, so one session upserts one
row. ``faq_answers`` counts the FAQ answers given in the session, so an anonymous visitor who
keeps one session token and asks three questions is counted three times (the anonymous FAQ line
counts answers). No name, phone, account, profile or message text is stored.
"""

from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE conversation_outcomes (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            session_hash text NOT NULL UNIQUE,
            branch_id bigint NOT NULL REFERENCES branches (id),
            started_at timestamptz NOT NULL,
            verified boolean NOT NULL,
            goal text CHECK (goal IN ('booking', 'reschedule', 'cancellation', 'faq')),
            handoff_kind text CHECK (handoff_kind IN ('urgent', 'patient_requested', 'other')),
            faq_answers integer NOT NULL DEFAULT 0 CHECK (faq_answers >= 0)
        );
        CREATE INDEX conversation_outcomes_started_idx
            ON conversation_outcomes (branch_id, started_at)
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE conversation_outcomes")
