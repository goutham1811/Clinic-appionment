"""Deletion requests and the memory view (plan sections 8.7 and 12; D35, D54).

A deletion request removes chats, memory facts and ticket text at once, replaces the name and
phone with a token and keeps only the minimal appointment rows until their retention ends (the
retention job then removes the shell; see ``app.jobs.retention``). The identity comes from the
server session. Nothing here logs or audits a phone number or message text.

Locking follows the shared order: account row, then the doctors of any held times, then the
pending rows.
"""

from datetime import datetime

from sqlalchemy import Connection, Engine, text

from app.audit import write_audit

DELETED_OUTCOME = "patient_deleted"
DELETION_TICKET = "deletion_requested"

KEPT_MESSAGE = (
    "Your request is done: your chats and saved memory are deleted and your details are removed. "
    "Your upcoming appointments remain, and reminders for them are stopped. The clinic front "
    "desk has been told and will handle them with you directly."
)
DONE_MESSAGE = "Your request is done: your chats and saved memory are deleted."

DELETED_NOW = (
    "Your chats and the assistant's memory are deleted now.",
    "Any messages and summaries from conversations with the front desk are deleted with them.",
    "Your saved SMS choices and any waiting-list entries are removed.",
)
KEPT_RECORDS = (
    "Your name and phone number are replaced by a token, so the clinic can no longer tell who the "
    "records belong to.",
    "Appointment records are kept until their retention period ends, then removed. Retention is "
    "set by the clinic and the legal advisor; the current setting is {years} years from the visit "
    "date.",
    "Confirmed future appointments stay, and their reminders stop.",
)
NEXT_STEPS = (
    "The front desk is told about each confirmed future appointment so it can handle them "
    "manually, with you directly.",
    "You will be signed out. You cannot undo this.",
)


class MemoryFactNotFound(Exception):
    pass


def request_deletion(engine: Engine, account_id: int, now: datetime) -> int:
    """Run the whole deletion in one transaction. Asking twice is harmless.

    Confirmed future appointments are kept, their reminders stop, and the branch front desk gets a
    placeholder ticket for each to handle by hand. Returns how many appointments were kept.
    """
    with engine.begin() as conn:
        account = conn.execute(
            text("SELECT user_id, deleted_at FROM patient_accounts WHERE id = :a FOR UPDATE"),
            {"a": account_id},
        ).one()
        if account.deleted_at is not None:
            return _count_kept(conn, account_id, now)
        _release_holds(conn, account_id)
        conn.execute(text("DELETE FROM chat_messages WHERE account_id = :a"), {"a": account_id})
        conn.execute(text("DELETE FROM memory_facts WHERE account_id = :a"), {"a": account_id})
        _clear_ticket_text(conn, account_id, now)
        conn.execute(text("DELETE FROM waitlist WHERE account_id = :a"), {"a": account_id})
        conn.execute(
            text(
                "UPDATE notifications SET status = 'cancelled' "
                "WHERE account_id = :a AND status = 'scheduled'"
            ),
            {"a": account_id},
        )
        conn.execute(text("DELETE FROM patient_sessions WHERE account_id = :a"), {"a": account_id})
        _strip_profiles(conn, account_id)
        conn.execute(
            text("UPDATE users SET name = NULL, phone = NULL, email = NULL WHERE id = :u"),
            {"u": account.user_id},
        )
        conn.execute(
            text(
                "UPDATE patient_accounts SET phone = :token, notice_email = NULL, "
                "consent_flags = '{}'::jsonb, deleted_at = :now WHERE id = :a"
            ),
            {"token": f"deleted-{account_id}", "now": now, "a": account_id},
        )
        write_audit(
            conn,
            actor=f"account:{account_id}",
            action="account.deletion_requested",
            entity="patient_account",
            entity_id=account_id,
            at=now,
        )
        return _tell_front_desk(conn, account_id, now)


def _count_kept(conn: Connection, account_id: int, now: datetime) -> int:
    return conn.execute(
        text(
            "SELECT count(*) FROM appointments "
            "WHERE account_id = :a AND status = 'confirmed' AND start_at > :now"
        ),
        {"a": account_id, "now": now},
    ).scalar_one()


def _tell_front_desk(conn: Connection, account_id: int, now: datetime) -> int:
    """One placeholder ticket per kept future appointment, at that appointment's branch.

    The ticket carries no summary, name, phone or text; staff see the appointment it names.
    """
    kept = conn.execute(
        text(
            "SELECT id, branch_id FROM appointments "
            "WHERE account_id = :a AND status = 'confirmed' AND start_at > :now ORDER BY id"
        ),
        {"a": account_id, "now": now},
    ).all()
    for appointment in kept:
        conn.execute(
            text(
                "INSERT INTO handoffs (account_id, branch_id, reason_code, priority, "
                "source_agent, appointment_id, opened_at, last_patient_activity_at) "
                "VALUES (:a, :b, :reason, 'normal', 'system', :ap, :now, :now)"
            ),
            {
                "a": account_id,
                "b": appointment.branch_id,
                "reason": DELETION_TICKET,
                "ap": appointment.id,
                "now": now,
            },
        )
    return len(kept)


def _release_holds(conn: Connection, account_id: int) -> None:
    """Drop the account's pending actions; lock their doctors first (account -> doctor -> row)."""
    doctor_ids = (
        conn.execute(
            text(
                "SELECT DISTINCT doctor_id FROM pending_actions "
                "WHERE account_id = :a AND doctor_id IS NOT NULL ORDER BY doctor_id"
            ),
            {"a": account_id},
        )
        .scalars()
        .all()
    )
    for doctor_id in doctor_ids:
        conn.execute(text("SELECT id FROM doctors WHERE id = :d FOR UPDATE"), {"d": doctor_id})
    conn.execute(text("DELETE FROM pending_actions WHERE account_id = :a"), {"a": account_id})


def _clear_ticket_text(conn: Connection, account_id: int, now: datetime) -> None:
    """Thread and summary text go with the chats (D54). Metadata stays; open tickets close."""
    conn.execute(
        text(
            "DELETE FROM handoff_messages WHERE handoff_id IN "
            "(SELECT id FROM handoffs WHERE account_id = :a)"
        ),
        {"a": account_id},
    )
    conn.execute(
        text(
            "UPDATE handoffs SET status = 'closed', closed_at = :now, outcome = :out "
            "WHERE account_id = :a AND status <> 'closed'"
        ),
        {"now": now, "out": DELETED_OUTCOME, "a": account_id},
    )
    conn.execute(
        text("UPDATE handoffs SET summary = NULL WHERE account_id = :a"), {"a": account_id}
    )


def _strip_profiles(conn: Connection, account_id: int) -> None:
    # Profiles nothing refers to go. The rest keep only what the schema requires
    # (a minor's consent time); the name becomes a token and the birth date goes.
    conn.execute(
        text(
            "DELETE FROM patient_profiles p WHERE p.account_id = :a "
            "AND NOT EXISTS (SELECT 1 FROM appointments x WHERE x.profile_id = p.id)"
        ),
        {"a": account_id},
    )
    conn.execute(
        text(
            "UPDATE patient_profiles SET name = 'deleted-' || id, date_of_birth = NULL, "
            "preferred_branch_id = NULL WHERE account_id = :a"
        ),
        {"a": account_id},
    )


def list_memory(conn: Connection, account_id: int) -> list[dict]:
    rows = conn.execute(
        text(
            "SELECT id, key, value, category, created_at FROM memory_facts "
            "WHERE account_id = :a ORDER BY id"
        ),
        {"a": account_id},
    ).all()
    return [
        {
            "id": r.id,
            "key": r.key,
            "value": r.value,
            "category": r.category,
            "created_at": r.created_at,
        }
        for r in rows
    ]


def delete_memory_fact(engine: Engine, account_id: int, fact_id: int) -> None:
    """Only the session's own facts; anyone else's looks the same as a missing one."""
    with engine.begin() as conn:
        conn.execute(
            text("SELECT id FROM patient_accounts WHERE id = :a FOR UPDATE"), {"a": account_id}
        )
        deleted = conn.execute(
            text("DELETE FROM memory_facts WHERE id = :i AND account_id = :a"),
            {"i": fact_id, "a": account_id},
        ).rowcount
    if not deleted:
        raise MemoryFactNotFound


def delete_all_memory(engine: Engine, account_id: int) -> int:
    with engine.begin() as conn:
        conn.execute(
            text("SELECT id FROM patient_accounts WHERE id = :a FOR UPDATE"), {"a": account_id}
        )
        return conn.execute(
            text("DELETE FROM memory_facts WHERE account_id = :a"), {"a": account_id}
        ).rowcount
