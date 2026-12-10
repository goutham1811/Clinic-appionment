"""Shared rollout state and the narrow agent_operator role (issue #113).

Revision ID: 0013
Revises: 0012

``agent_rollout`` holds one row per agent that differs from the default (version v1, enabled), so
a fresh database means "every agent on v1, none disabled". It holds agent names, version labels
and a percentage only. ``agent_operator`` may run the canary, rollback, disable and enable
controls and nothing else (docs/admin-access.md).
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None

OLD_ROLES = "('patient', 'staff', 'admin', 'privacy_officer')"
NEW_ROLES = "('patient', 'staff', 'admin', 'privacy_officer', 'agent_operator')"


def upgrade() -> None:
    op.execute("ALTER TABLE users DROP CONSTRAINT users_role_check")
    op.execute(f"ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN {NEW_ROLES})")
    op.execute(
        """
        CREATE TABLE agent_rollout (
            agent text PRIMARY KEY,
            disabled boolean NOT NULL DEFAULT false,
            stable_version text NOT NULL DEFAULT 'v1',
            previous_version text,
            canary_version text,
            canary_percent integer NOT NULL DEFAULT 0 CHECK (canary_percent BETWEEN 0 AND 100),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE agent_rollout")
    op.execute("DELETE FROM users WHERE role = 'agent_operator'")
    op.execute("ALTER TABLE users DROP CONSTRAINT users_role_check")
    op.execute(f"ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN {OLD_ROLES})")
