"""Per-kind outage markers so a late or out-of-order open or close loses nothing (issue #123).

Revision ID: 0014
Revises: 0013

Two workers' writers reach PostgreSQL in no fixed order. ``outage_markers`` keeps one row per
outage kind with two event times, so an open and a close compare when things happened instead
of when they arrived: ``last_closed_at`` (the latest close seen, even when nothing was open) and
``pending_open_at`` (the latest open skipped because a row was already open). It holds times
only, no message text, identity or session.
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE outage_markers (
            kind text PRIMARY KEY,
            last_closed_at timestamptz,
            pending_open_at timestamptz
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE outage_markers")
