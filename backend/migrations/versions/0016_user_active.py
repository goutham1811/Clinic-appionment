"""users.active: an account can be turned off without deleting it (issue #187).

Revision ID: 0016
Revises: 0015

Every account that exists stays active. Sign-in and the staff session lookup refuse an inactive
one; the account keeps its audit history and can be turned on again.
"""

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE users ADD COLUMN active boolean NOT NULL DEFAULT true")


def downgrade() -> None:
    op.execute("ALTER TABLE users DROP COLUMN active")
