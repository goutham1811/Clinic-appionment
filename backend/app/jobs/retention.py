"""Retention deletion job.

The ``retention`` table (``data_class``, ``keep_days``) drives deletion: change a value there
and the next run follows it. Each data class has one purger. A class whose table does not
exist yet has no purger and is reported as ``None``; the slice that creates its table
registers one here.

``keep_days`` NULL means "never delete by age" (memory facts live until the patient deletes
them). Cutoffs are computed from the ``now`` passed in, never from the database clock, so
tests move time with the controllable clock.
"""

from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import Connection, Engine, text

Purger = Callable[[Connection, datetime], int]


def _delete_appointments(conn: Connection, cutoff: datetime) -> int:
    # The period of records and anonymised rows runs from the visit date.
    deleted = conn.execute(
        text("DELETE FROM appointments WHERE start_at < :c"), {"c": cutoff}
    ).rowcount
    _drop_empty_deleted_accounts(conn)
    return deleted


def _drop_empty_deleted_accounts(conn: Connection) -> None:
    """Remove the anonymised shells of deleted accounts once nothing needs them (PRV-07).

    A deleted account (``deleted_at`` set) is kept only for its appointment rows and its ticket
    metadata; when both are gone, the profiles, the account and its user row go too.
    """
    conn.execute(
        text(
            "DELETE FROM patient_profiles p USING patient_accounts a "
            "WHERE p.account_id = a.id AND a.deleted_at IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM appointments x WHERE x.profile_id = p.id) "
            "AND NOT EXISTS (SELECT 1 FROM waitlist w WHERE w.profile_id = p.id)"
        )
    )
    gone = (
        "SELECT a.id FROM patient_accounts a WHERE a.deleted_at IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM appointments x WHERE x.account_id = a.id) "
        "AND NOT EXISTS (SELECT 1 FROM handoffs h WHERE h.account_id = a.id) "
        "AND NOT EXISTS (SELECT 1 FROM patient_profiles p WHERE p.account_id = a.id)"
    )
    for table in (
        "notifications",
        "chat_messages",
        "memory_facts",
        "waitlist",
        "pending_actions",
        "patient_sessions",
    ):
        conn.execute(text(f"DELETE FROM {table} WHERE account_id IN ({gone})"))
    shells = (
        conn.execute(text(f"DELETE FROM patient_accounts WHERE id IN ({gone}) RETURNING user_id"))
        .scalars()
        .all()
    )
    if shells:
        conn.execute(text("DELETE FROM users WHERE id = ANY(:ids)"), {"ids": shells})


def _delete_audit_log(conn: Connection, cutoff: datetime) -> int:
    return conn.execute(text("DELETE FROM audit_log WHERE at < :c"), {"c": cutoff}).rowcount


def _clear_handoff_text(conn: Connection, cutoff: datetime) -> int:
    # The period of summary and thread text runs from the ticket's close; the metadata stays.
    # The count is tickets whose text was cleared, including those with a thread but no
    # summary (#116).
    thread = conn.execute(
        text(
            "DELETE FROM handoff_messages WHERE handoff_id IN "
            "(SELECT id FROM handoffs WHERE status = 'closed' AND closed_at < :c) "
            "RETURNING handoff_id"
        ),
        {"c": cutoff},
    ).all()
    summaries = conn.execute(
        text(
            "UPDATE handoffs SET summary = NULL "
            "WHERE status = 'closed' AND closed_at < :c AND summary IS NOT NULL RETURNING id"
        ),
        {"c": cutoff},
    ).all()
    return len({row[0] for row in thread} | {row[0] for row in summaries})


def _delete_handoff_metadata(conn: Connection, cutoff: datetime) -> int:
    deleted = conn.execute(
        text("DELETE FROM handoffs WHERE status = 'closed' AND closed_at < :c"), {"c": cutoff}
    ).rowcount
    _drop_empty_deleted_accounts(conn)
    return deleted


def _delete_chat_messages(conn: Connection, cutoff: datetime) -> int:
    return conn.execute(
        text("DELETE FROM chat_messages WHERE created_at < :c"), {"c": cutoff}
    ).rowcount


def _delete_memory_facts(conn: Connection, cutoff: datetime) -> int:
    # keep_days is NULL by default (the run skips this purger): facts live until the patient
    # deletes them. The admin route refuses a period; a number set directly in the table applies.
    return conn.execute(
        text("DELETE FROM memory_facts WHERE created_at < :c"), {"c": cutoff}
    ).rowcount


def _delete_operational_records(conn: Connection, cutoff: datetime) -> int:
    # Outage records and the anonymous urgent counters hold no message text or identity.
    outages = conn.execute(
        text("DELETE FROM outage_records WHERE started_at < :c"), {"c": cutoff}
    ).rowcount
    counters = conn.execute(
        text("DELETE FROM anonymous_urgent_counts WHERE day < :d"), {"d": cutoff.date()}
    ).rowcount
    return outages + counters


def _delete_expired_pending_actions(conn: Connection, cutoff: datetime) -> int:
    # Expired (or lapsed but not yet marked) pending actions are purged by time since expiry.
    return conn.execute(
        text(
            "DELETE FROM pending_actions "
            "WHERE status IN ('pending', 'expired', 'discarded') AND expires_at < :c"
        ),
        {"c": cutoff},
    ).rowcount


def _delete_otp_logs(conn: Connection, cutoff: datetime) -> int:
    # Patient sessions end within 12 hours and the shortest period is a day, so any session
    # past the cutoff is dead and goes with the OTP request logs.
    conn.execute(text("DELETE FROM patient_sessions WHERE created_at < :c"), {"c": cutoff})
    # Walk-in read-back codes are the same kind of record.
    conn.execute(text("DELETE FROM phone_read_backs WHERE requested_at < :c"), {"c": cutoff})
    return conn.execute(
        text("DELETE FROM otp_requests WHERE requested_at < :c"), {"c": cutoff}
    ).rowcount


def _delete_expired_waitlist_entries(conn: Connection, cutoff: datetime) -> int:
    # Matching ignores an entry once its window has passed; the row is kept for keep_days after
    # window_end (30 by default, D58) and then removed. Entries still inside their window, or
    # inside the grace period, are untouched.
    return conn.execute(text("DELETE FROM waitlist WHERE window_end < :c"), {"c": cutoff}).rowcount


PURGERS: dict[str, Purger] = {
    "chat_transcript": _delete_chat_messages,
    "memory_fact": _delete_memory_facts,
    "operational_record": _delete_operational_records,
    "appointment_record": _delete_appointments,
    "audit_log": _delete_audit_log,
    "handoff_text": _clear_handoff_text,
    "handoff_metadata": _delete_handoff_metadata,
    "expired_pending_action": _delete_expired_pending_actions,
    "otp_request_log": _delete_otp_logs,
    "expired_waitlist_entry": _delete_expired_waitlist_entries,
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
