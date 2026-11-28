"""Admin configuration: price and policy history (plan sections 6 and 9.8).

``policies`` already carries a ``version`` and ``updated_by``. ``policy_versions`` keeps what each
version said, so a past policy text can be read back. ``price_versions`` does the same for a
service price and for a per-doctor override (``doctor_id`` set; a null ``price`` means the
override was cleared). The version-1 row of something that existed before its first admin change
has no author or time: nobody recorded them.

The audit log (before and after) stays the record of who changed what; these tables are the
numbered history.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

SCHEMA = """
CREATE TABLE policy_versions (
    policy_id bigint NOT NULL REFERENCES policies (id),
    version integer NOT NULL,
    title text NOT NULL,
    body text,
    value jsonb,
    changed_by bigint REFERENCES users (id),
    changed_at timestamptz,
    PRIMARY KEY (policy_id, version)
);

CREATE TABLE price_versions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service_id bigint NOT NULL REFERENCES services (id),
    doctor_id bigint REFERENCES doctors (id),
    version integer NOT NULL,
    price numeric(10, 2) CHECK (price >= 0),
    changed_by bigint REFERENCES users (id),
    changed_at timestamptz
);
-- One numbered history per service price, and one per doctor override.
CREATE UNIQUE INDEX price_versions_scope_version ON price_versions
    (service_id, COALESCE(doctor_id, 0), version);
"""


def upgrade() -> None:
    op.execute(SCHEMA)


def downgrade() -> None:
    op.execute("DROP TABLE price_versions")
    op.execute("DROP TABLE policy_versions")
