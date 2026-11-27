"""System defaults every environment needs, installed by migration 0001 (not demo data).

``policies`` holds the A10 defaults as typed values and ``retention`` holds the deletion
periods that drive the retention job. Both are editable afterwards (admin changes, the clinic's
sign-off). Changing a default here affects new databases only; an existing database needs its
own migration.
"""

import json

from sqlalchemy import Connection, text

# Policy defaults from plan A10 and section A.2, stored as typed values.
POLICIES = [
    ("hold_minutes", "Slot hold time", 5),
    ("max_active_holds", "Active holds per account", 1),
    ("booking_window_days", "Booking window (days ahead)", 60),
    ("min_notice_hours", "Minimum notice (hours)", 2),
    ("max_reschedules", "Reschedules per appointment", 2),
    ("staged_request_minutes", "Staged request lifetime", 10),
    ("slot_token_minutes", "Slot token lifetime", 10),
    ("cancel_until_start", "Cancel or reschedule allowed until the start time", True),
]

# Retention defaults from plan section 12 (D15, D46, D54). keep_days None: kept until the
# patient deletes it or closes the account.
RETENTION = [
    ("chat_transcript", 90),
    ("memory_fact", None),
    ("appointment_record", 3 * 365),
    ("audit_log", 3 * 365),
    ("handoff_text", 90),
    ("handoff_metadata", 3 * 365),
    ("otp_request_log", 30),
    ("operational_record", 3 * 365),
    ("expired_pending_action", 1),
]


def install_defaults(conn: Connection) -> None:
    """Insert the default policies and retention rows. Existing rows are left alone."""
    for key, title, value in POLICIES:
        conn.execute(
            text(
                "INSERT INTO policies (key, title, value) VALUES (:k, :t, CAST(:v AS jsonb)) "
                "ON CONFLICT (key) DO NOTHING"
            ),
            {"k": key, "t": title, "v": json.dumps(value)},
        )
    for data_class, keep_days in RETENTION:
        conn.execute(
            text(
                "INSERT INTO retention (data_class, keep_days) VALUES (:c, :k) "
                "ON CONFLICT (data_class) DO NOTHING"
            ),
            {"c": data_class, "k": keep_days},
        )
