"""Staff and admin login: sessions, admin alerts and TOTP replay protection (plan section 12).

``staff_sessions`` holds the server-side session for staff, admin and privacy-officer logins.
The token is stored hashed and the 30-minute idle limit (D21) is checked against
``last_seen_at``. Patient sessions stay in ``patient_sessions``, so a token from one kind of
login never opens the other kind of route.

``admin_alerts`` is the durable alert raised when an account is locked (D47). It holds an event
name and an account id, nothing else. Email to the admins is sent on top of it.

``users.last_totp_step`` is the last TOTP time step accepted for the account, so one code
cannot be used twice. The lock and counter columns (``failed_logins``, ``locked_until``)
already exist in the base schema.

Revision ID: 0003
Revises: 0002
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

SCHEMA = """
ALTER TABLE users ADD COLUMN last_totp_step bigint;

CREATE TABLE staff_sessions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    token_hash text NOT NULL UNIQUE,
    user_id bigint NOT NULL REFERENCES users (id),
    created_at timestamptz NOT NULL,
    last_seen_at timestamptz NOT NULL
);
CREATE INDEX staff_sessions_user_idx ON staff_sessions (user_id);

CREATE TABLE admin_alerts (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kind text NOT NULL,
    user_id bigint REFERENCES users (id),
    created_at timestamptz NOT NULL
);
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    op.execute("DROP TABLE admin_alerts")
    op.execute("DROP TABLE staff_sessions")
    op.execute("ALTER TABLE users DROP COLUMN last_totp_step")
