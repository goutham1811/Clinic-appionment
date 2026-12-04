"""Privacy, retention and deletion (plan sections 6, 8.7 and 12; D35, D54).

``chat_messages`` is the chat transcript table. It holds free text, so it follows the
``chat_transcript`` retention class (90 days from the message) and goes with a deletion request.

``outage_records`` and ``anonymous_urgent_counts`` are the content-free operational records of
D50 and D53 (urgent classifier outages and the per-day anonymous urgent counter). They hold no
message text, IP or session id, and follow the ``operational_record`` class (3 years).

``patient_accounts.deleted_at`` marks an account whose owner asked for deletion. The row stays
only as a minimal shell for the appointment rows that are kept until their retention ends; the
phone and name are replaced with a token.

Revision ID: 0010
Revises: 0009
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

SCHEMA = """
CREATE TABLE chat_messages (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES patient_accounts (id),
    role text NOT NULL CHECK (role IN ('patient', 'assistant')),
    body text NOT NULL,
    created_at timestamptz NOT NULL
);
CREATE INDEX chat_messages_account_idx ON chat_messages (account_id, id);
CREATE INDEX chat_messages_created_idx ON chat_messages (created_at);

CREATE TABLE outage_records (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind text NOT NULL,
    started_at timestamptz NOT NULL,
    ended_at timestamptz,
    unscreened_messages integer NOT NULL DEFAULT 0 CHECK (unscreened_messages >= 0)
);
CREATE INDEX outage_records_started_idx ON outage_records (started_at);

CREATE TABLE anonymous_urgent_counts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    day date NOT NULL,
    branch_id bigint REFERENCES branches (id),  -- NULL: no branch selected ("unknown")
    stage text NOT NULL CHECK (stage IN ('keyword', 'classifier')),
    count integer NOT NULL DEFAULT 0 CHECK (count >= 0)
);
CREATE UNIQUE INDEX anonymous_urgent_counts_key
    ON anonymous_urgent_counts (day, COALESCE(branch_id, 0), stage);

ALTER TABLE patient_accounts ADD COLUMN deleted_at timestamptz;

-- A deletion request leaves a placeholder ticket for the branch front desk for each confirmed
-- future appointment that is kept. There can be several per account, so they sit outside the
-- one-open-ticket-per-account rule, and each names its appointment.
ALTER TABLE handoffs ADD COLUMN appointment_id bigint REFERENCES appointments (id)
    ON DELETE SET NULL;
DROP INDEX handoffs_one_open_per_account;
CREATE UNIQUE INDEX handoffs_one_open_per_account ON handoffs (account_id)
    WHERE status <> 'closed' AND reason_code <> 'deletion_requested';
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    op.execute(
        "DELETE FROM handoff_messages WHERE handoff_id IN "
        "(SELECT id FROM handoffs WHERE reason_code = 'deletion_requested')"
    )
    op.execute("DELETE FROM handoffs WHERE reason_code = 'deletion_requested'")
    op.execute("DROP INDEX handoffs_one_open_per_account")
    op.execute(
        "CREATE UNIQUE INDEX handoffs_one_open_per_account ON handoffs (account_id) "
        "WHERE status <> 'closed'"
    )
    op.execute("ALTER TABLE handoffs DROP COLUMN appointment_id")
    op.execute("ALTER TABLE patient_accounts DROP COLUMN deleted_at")
    op.execute("DROP TABLE anonymous_urgent_counts")
    op.execute("DROP TABLE outage_records")
    op.execute("DROP TABLE chat_messages")
