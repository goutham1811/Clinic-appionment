"""anonymous_urgent_counts: allow the stage ``model`` (issue #192).

Revision ID: 0016
Revises: 0015

The pre-screen flags an anonymous urgent message by keyword or by classifier, and the orchestrator
model can still flag one that both let through. That third case had no stage to be stored under.
The table stays counts only. The old CHECK has no place for ``model``, so the downgrade adds those
counts to ``classifier`` for the same day and branch: the totals stay right, the split does not.
"""

from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE anonymous_urgent_counts
            DROP CONSTRAINT anonymous_urgent_counts_stage_check,
            ADD CONSTRAINT anonymous_urgent_counts_stage_check
                CHECK (stage IN ('keyword', 'classifier', 'model'))
        """
    )


def downgrade() -> None:
    op.execute(
        """
        INSERT INTO anonymous_urgent_counts (day, branch_id, stage, count)
            SELECT day, branch_id, 'classifier', count
            FROM anonymous_urgent_counts WHERE stage = 'model'
            ON CONFLICT (day, COALESCE(branch_id, 0), stage)
            DO UPDATE SET count = anonymous_urgent_counts.count + EXCLUDED.count;
        DELETE FROM anonymous_urgent_counts WHERE stage = 'model';
        ALTER TABLE anonymous_urgent_counts
            DROP CONSTRAINT anonymous_urgent_counts_stage_check,
            ADD CONSTRAINT anonymous_urgent_counts_stage_check
                CHECK (stage IN ('keyword', 'classifier'))
        """
    )
