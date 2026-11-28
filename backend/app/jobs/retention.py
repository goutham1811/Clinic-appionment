"""Retention deletion job.

The ``retention`` table (``data_class``, ``keep_days``) drives deletion: change a value there
and the next run follows it. Each data class has one purger. A class whose table does not
exist yet (chat transcripts, memory facts, operational records) has no purger and is
reported as ``None``; the slice that creates its table registers one here.

``keep_days`` NULL means "never delete by age" (memory facts live until the patient deletes
them). Cutoffs are computed from the ``now`` passed in, never from the database clock, so
tests move time with the controllable clock.
"""

from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import Connection, Engine, text

Purger = Callable[[Connection, datetime], int]


def _delete_appointments(conn: Connection, cutoff: datetime) -> int:
    # Records and anonymised rows are kept 3 years from the visit date.
    return conn.execute(
        text("DELETE FROM appointments WHERE start_at < :c"), {"c": cutoff}
    ).rowcount


def _delete_audit_log(conn: Connection, cutoff: datetime) -> int:
    return conn.execute(text("DELETE FROM audit_log WHERE at < :c"), {"c": cutoff}).rowcount


def _clear_handoff_text(conn: Connection, cutoff: datetime) -> int:
    # Summary and thread text go 90 days after the ticket closes; the metadata stays.
    conn.execute(
        text(
            "DELETE FROM handoff_messages WHERE handoff_id IN "
            "(SELECT id FROM handoffs WHERE status = 'closed' AND closed_at < :c)"
        ),
        {"c": cutoff},
    )
    return conn.execute(
        text(
            "UPDATE handoffs SET summary = NULL "
            "WHERE status = 'closed' AND closed_at < :c AND summary IS NOT NULL"
        ),
        {"c": cutoff},
    ).rowcount


def _delete_handoff_metadata(conn: Connection, cutoff: datetime) -> int:
    return conn.execute(
        text("DELETE FROM handoffs WHERE status = 'closed' AND closed_at < :c"), {"c": cutoff}
    ).rowcount


def _delete_expired_pending_actions(conn: Connection, cutoff: datetime) -> int:
    # Expired (or lapsed but not yet marked) pending actions are purged a day after expiry.
    return conn.execute(
        text(
            "DELETE FROM pending_actions "
            "WHERE status IN ('pending', 'expired', 'discarded') AND expires_at < :c"
        ),
        {"c": cutoff},
    ).rowcount


def _delete_otp_logs(conn: Connection, cutoff: datetime) -> int:
    # OTP request logs go after 30 days. Patient sessions end within 12 hours, so any session
    # that old is long dead and goes with them.
    conn.execute(text("DELETE FROM patient_sessions WHERE created_at < :c"), {"c": cutoff})
    # Walk-in read-back codes are the same kind of record.
    conn.execute(text("DELETE FROM phone_read_backs WHERE requested_at < :c"), {"c": cutoff})
    return conn.execute(
        text("DELETE FROM otp_requests WHERE requested_at < :c"), {"c": cutoff}
    ).rowcount


PURGERS: dict[str, Purger] = {
    "appointment_record": _delete_appointments,
    "audit_log": _delete_audit_log,
    "handoff_text": _clear_handoff_text,
    "handoff_metadata": _delete_handoff_metadata,
    "expired_pending_action": _delete_expired_pending_actions,
    "otp_request_log": _delete_otp_logs,
}


def run_retention(engine: Engine, now: datetime) -> dict[str, int | None]:
    """Apply every retention row. Returns rows affected per data class (None: no purger yet)."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    results: dict[str, int | None] = {}
    with engine.begin() as conn:
        rows = conn.execute(text("SELECT data_class, keep_days FROM retention ORDER BY id")).all()
        for data_class, keep_days in rows:
            purger = PURGERS.get(data_class)
            if purger is None:
                results[data_class] = None
            elif keep_days is None:
                results[data_class] = 0
            else:
                results[data_class] = purger(conn, now - timedelta(days=keep_days))
    return results
