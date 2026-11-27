"""Patient login: OTP request log and patient sessions (plan sections 6 and 12).

``otp_requests`` is the OTP request log (30-day retention, D54) and the source for the OTP
rate limits, so limits survive a Redis loss and follow the controllable clock. It holds only
keyed hashes of the phone, the IP and the code.

``patient_sessions`` holds the server-side session. The token is stored hashed. The idle and
hard-cap limits (D31) are checked against ``last_seen_at`` and ``created_at``.

Revision ID: 0002
Revises: 0001
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

SCHEMA = """
CREATE TABLE otp_requests (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    phone_hash text NOT NULL,
    ip_hash text NOT NULL,
    nonce text NOT NULL,
    code_hash text NOT NULL,
    attempts integer NOT NULL DEFAULT 0,
    consumed_at timestamptz,
    requested_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL
);
CREATE INDEX otp_requests_phone_idx ON otp_requests (phone_hash, requested_at);
CREATE INDEX otp_requests_ip_idx ON otp_requests (ip_hash, requested_at);

CREATE TABLE patient_sessions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    token_hash text NOT NULL UNIQUE,
    account_id bigint NOT NULL REFERENCES patient_accounts (id),
    created_at timestamptz NOT NULL,
    last_seen_at timestamptz NOT NULL
);
CREATE INDEX patient_sessions_account_idx ON patient_sessions (account_id);
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    op.execute("DROP TABLE patient_sessions")
    op.execute("DROP TABLE otp_requests")
