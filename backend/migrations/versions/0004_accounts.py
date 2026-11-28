"""Accounts, dependents and walk-ins (plan sections 6, 9.7 and 12; D10, D30).

``phone_read_backs`` holds the read-back code staff use to verify a walk-in's phone: a code is
texted to the number, the person reads it out and staff type it in (D30). A code belongs to
the staff member who asked for it, works once, and expires. Like ``otp_requests`` it holds only
keyed hashes and follows the 30-day OTP log retention.

A patient account has at most one ``self`` profile.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

SCHEMA = """
CREATE TABLE phone_read_backs (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    staff_user_id bigint NOT NULL REFERENCES users (id),
    phone_hash text NOT NULL,
    nonce text NOT NULL,
    code_hash text NOT NULL,
    attempts integer NOT NULL DEFAULT 0,
    consumed_at timestamptz,
    requested_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL
);
CREATE INDEX phone_read_backs_phone_idx ON phone_read_backs (phone_hash, requested_at);

CREATE UNIQUE INDEX patient_profiles_one_self_key
    ON patient_profiles (account_id) WHERE relationship = 'self';
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    op.execute("DROP INDEX patient_profiles_one_self_key")
    op.execute("DROP TABLE phone_read_backs")
