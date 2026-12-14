"""The shared human handoff mechanism (plan sections 6 and 8.6): tickets, the thread, staffed
hours, the 15-minute fallback, "never mind", the content-free SMS nudge, the 24-hour auto-close
and urgent escalation (D52).

One open ticket per patient account (D52 and gate 18): a repeat call updates it. The identity
always comes from the server session; nothing here takes a patient from a request argument.
Message text and summaries never reach logs or the audit log.
"""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, get_args

from sqlalchemy import Connection, Engine, text

from app.audit import write_audit
from app.auth.sessions import HARD_CAP, IDLE_TIMEOUT, utc_iso
from app.config import Settings
from app.metrics import Metrics
from app.notifications.sms import SmsProvider
from app.notifications.templates import render
from app.staffed_hours import desk_is_staffed, next_desk_opening
from app.timeutil import to_branch_time

log = logging.getLogger(__name__)

# Triggers in plan section 8.6.
ReasonCode = Literal[
    "not_in_data",
    "patient_request",
    "complaint",
    "repeated_failure",
    "urgent",
    "distress",
    "agent_error",
]
SourceAgent = Literal["orchestrator", "booking", "reschedule", "cancellation", "faq"]
Priority = Literal["normal", "urgent"]
REASON_CODES = get_args(ReasonCode)
SOURCE_AGENTS = get_args(SourceAgent)
PRIORITIES = get_args(Priority)
OPEN_STATUSES = ("open", "claimed")

EMERGENCY_LINE = "112 or 108"
# Staff see the summary plus this many of the latest messages, in the one ticket (D33).
STAFF_VIEW_MESSAGES = 10
# What a ticket opened by an urgent message says. The patient's own words go only in the thread.
URGENT_ALERT_PENDING_RETRY_SECONDS = 120
URGENT_SUMMARY = "Urgent message from the patient. See the thread."


class VerificationRequired(Exception):
    """No ticket without a verified phone (D13)."""


class BranchRequired(Exception):
    """No branch was given and the account has no preferred branch."""


class BranchNotFound(Exception):
    pass


class NoOpenHandoff(Exception):
    pass


class HandoffNotFound(Exception):
    pass


class HandoffClosed(Exception):
    pass


class NotUrgent(Exception):
    """Only an urgent ticket has an acknowledgement."""


@dataclass(frozen=True)
class CreateResult:
    created: bool
    handoff: dict[str, Any]
    desk: dict[str, Any]


@dataclass(frozen=True)
class UrgentResult:
    created: bool
    escalated: bool  # True only for the message that made the escalation event
    handoff: dict[str, Any]
    desk: dict[str, Any]
    emergency: dict[str, Any]


def _handoff_view(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "status": row.status,
        "priority": row.priority,
        "reason_code": row.reason_code,
        "source_agent": row.source_agent,
        "branch_id": row.branch_id,
        "opened_at": utc_iso(row.opened_at),
        "queued_for": None if row.queued_for is None else utc_iso(row.queued_for),
        "first_response_at": (
            None if row.first_response_at is None else utc_iso(row.first_response_at)
        ),
    }


def _local_date_time(value: datetime, timezone: str) -> str:
    local = to_branch_time(value, timezone)  # always the full date: the overnight shift crosses it
    return f"{local:%A} {local.day} {local:%B %Y} at {local:%H:%M} {local.tzname()}"


def desk_status(branch: Any, now: datetime) -> dict[str, Any]:
    """What the chat tells the patient about the desk. Outside staffed hours it names the time the
    desk next opens and the branch phone, and makes no more specific promise (D38)."""
    staffed = desk_is_staffed(branch.staffed_hours, branch.timezone, now)
    if staffed:
        return {
            "staffed": True,
            "next_opens_at": None,
            "branch_phone": branch.phone,
            "message": "Your request has been passed to the branch team. They will reply here.",
        }
    opens = next_desk_opening(branch.staffed_hours, branch.timezone, now)
    message = "Our desk is closed right now."
    if opens is not None:
        message += f" It next opens on {_local_date_time(opens, branch.timezone)}."
    message += f" Your request is queued. For anything urgent, call the branch on {branch.phone}."
    return {
        "staffed": False,
        "next_opens_at": None if opens is None else utc_iso(opens),
        "branch_phone": branch.phone,
        "message": message,
    }


def fallback_notice(
    handoff: Any, branch: Any, now: datetime, settings: Settings
) -> dict[str, Any] | None:
    """After 15 minutes without a reply during staffed hours, the chat shows the branch phone
    (D4). A ticket queued overnight is counted from the moment the desk opens. An urgent ticket
    keeps the 112/108 line (D52)."""
    if handoff.status not in OPEN_STATUSES or handoff.first_response_at is not None:
        return None
    counted_from = max(handoff.opened_at, handoff.queued_for or handoff.opened_at)
    if now < counted_from + timedelta(minutes=settings.handoff_fallback_minutes):
        return None
    if handoff.priority != "urgent" and not desk_is_staffed(
        branch.staffed_hours, branch.timezone, now
    ):
        return None  # the closed-desk message already names the next opening (#116)
    message = f"We have not been able to reply yet. You can call the branch on {branch.phone}."
    if handoff.priority == "urgent":
        message = f"If this is an emergency, call {EMERGENCY_LINE} now. " + message
    return {
        "branch_phone": branch.phone,
        "emergency_line": EMERGENCY_LINE if handoff.priority == "urgent" else None,
        "message": message,
    }


def anonymous_branches(engine: Engine, branch_id: int | None) -> list[dict[str, Any]]:
    """Branch numbers for a caller who cannot get a ticket: the chosen branch, or all of them."""
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT id, phone FROM branches WHERE active "
                "AND (CAST(:b AS bigint) IS NULL OR id = :b) ORDER BY id"
            ),
            {"b": branch_id},
        ).all()
    return [{"id": row.id, "phone": row.phone} for row in rows]


def _branch(conn: Connection, branch_id: int) -> Any:
    return conn.execute(
        text(
            "SELECT id, name, phone, emergency_contact, timezone, staffed_hours "
            "FROM branches WHERE id = :b"
        ),
        {"b": branch_id},
    ).one()


def _resolve_branch(conn: Connection, account_id: int, branch_id: int | None) -> Any:
    if branch_id is None:
        branch_id = conn.execute(
            text(
                "SELECT preferred_branch_id FROM patient_profiles "
                "WHERE account_id = :a AND preferred_branch_id IS NOT NULL ORDER BY id LIMIT 1"
            ),
            {"a": account_id},
        ).scalar_one_or_none()
        if branch_id is None:
            raise BranchRequired
    row = conn.execute(
        text(
            "SELECT id, name, phone, emergency_contact, timezone, staffed_hours "
            "FROM branches WHERE id = :b AND active"
        ),
        {"b": branch_id},
    ).one_or_none()
    if row is None:
        raise BranchNotFound
    return row


def _open_handoff(conn: Connection, account_id: int, *, lock: bool = False) -> Any | None:
    return conn.execute(
        text(
            "SELECT * FROM handoffs WHERE account_id = :a AND status <> 'closed'"
            + (" FOR UPDATE" if lock else "")
        ),
        {"a": account_id},
    ).one_or_none()


# Review notes kept as decisions, not defects (#76):
# - A repeat create_handoff call returns the open ticket before the branch is resolved, so a
#   bad branch_id on a repeat call is ignored: a ticket never moves branch.
# - staff_view_ticket does not filter closed tickets (the inbox does): staff may open a closed
#   ticket of their own branch from a link, and every view is audited.
# - The urgent emergency-contact alert is at-least-once (decided by the captain): a duplicate
#   is possible after the 120 s retry window.
def create_handoff(
    engine: Engine,
    account_id: int,
    now: datetime,
    *,
    branch_id: int | None,
    reason_code: str,
    source_agent: str,
    summary: str | None,
    priority: str,
) -> CreateResult:
    """Open the account's ticket, or update the open one. Writes to one account are serialized
    by the account row lock, so two devices cannot both open a ticket."""
    with engine.begin() as conn:
        return _open_or_update(
            conn,
            account_id,
            now,
            branch_id=branch_id,
            reason_code=reason_code,
            source_agent=source_agent,
            summary=summary,
            priority=priority,
        )


def _open_or_update(
    conn: Connection,
    account_id: int,
    now: datetime,
    *,
    branch_id: int | None,
    reason_code: str,
    source_agent: str,
    summary: str | None,
    priority: str,
    keep_summary: bool = False,
) -> CreateResult:
    verified = conn.execute(
        text("SELECT verified FROM patient_accounts WHERE id = :a FOR UPDATE"),
        {"a": account_id},
    ).scalar_one_or_none()
    if not verified:
        raise VerificationRequired
    existing = _open_handoff(conn, account_id, lock=True)
    if existing is not None:
        return _update_open_handoff(
            conn,
            existing,
            now,
            reason_code=reason_code,
            summary=None if keep_summary else summary,
            priority=priority,
        )
    branch = _resolve_branch(conn, account_id, branch_id)
    staffed = desk_is_staffed(branch.staffed_hours, branch.timezone, now)
    queued_for = None if staffed else next_desk_opening(branch.staffed_hours, branch.timezone, now)
    row = conn.execute(
        text(
            "INSERT INTO handoffs (account_id, branch_id, reason_code, priority, "
            "source_agent, summary, status, opened_at, created_at, queued_for, "
            "last_patient_activity_at) "
            "VALUES (:a, :b, :reason, :priority, :agent, :summary, 'open', :now, :now, "
            ":queued, :now) RETURNING *"
        ),
        {
            "a": account_id,
            "b": branch.id,
            "reason": reason_code,
            "priority": priority,
            "agent": source_agent,
            "summary": summary,
            "now": now,
            "queued": queued_for,
        },
    ).one()
    write_audit(
        conn,
        actor=f"account:{account_id}",
        action="handoff.create",
        entity="handoff",
        entity_id=row.id,
        at=now,
        after={
            "branch_id": branch.id,
            "reason_code": reason_code,
            "priority": priority,
            "source_agent": source_agent,
            "queued": queued_for is not None,
        },
    )
    return CreateResult(True, _handoff_view(row), desk_status(branch, now))


def _update_open_handoff(
    conn: Connection,
    existing: Any,
    now: datetime,
    *,
    reason_code: str,
    summary: str | None,
    priority: str,
) -> CreateResult:
    # Priority only goes up: a normal call never lowers an urgent ticket.
    new_priority = "urgent" if "urgent" in (existing.priority, priority) else "normal"
    row = conn.execute(
        text(
            "UPDATE handoffs SET reason_code = :reason, priority = :priority, "
            "summary = COALESCE(:summary, summary), last_patient_activity_at = :now "
            "WHERE id = :id RETURNING *"
        ),
        {
            "reason": reason_code,
            "priority": new_priority,
            "summary": summary,
            "now": now,
            "id": existing.id,
        },
    ).one()
    write_audit(
        conn,
        actor=f"account:{existing.account_id}",
        action="handoff.update",
        entity="handoff",
        entity_id=existing.id,
        at=now,
        before={"reason_code": existing.reason_code, "priority": existing.priority},
        after={"reason_code": reason_code, "priority": new_priority},
    )
    return CreateResult(False, _handoff_view(row), desk_status(_branch(conn, row.branch_id), now))


def current_handoff(engine: Engine, settings: Settings, account_id: int, now: datetime) -> dict:
    """What the chat shows for the account's open ticket. No ticket: the assistant is handling
    the thread."""
    with engine.connect() as conn:
        handoff = _open_handoff(conn, account_id)
        if handoff is None:
            return {"handoff": None, "assistant_active": True, "desk": None, "fallback": None}
        branch = _branch(conn, handoff.branch_id)
    return {
        "handoff": _handoff_view(handoff),
        "assistant_active": False,  # the AI stays out of the thread while a ticket is open
        "desk": desk_status(branch, now),
        "fallback": fallback_notice(handoff, branch, now, settings),
    }


def never_mind(engine: Engine, account_id: int, now: datetime) -> None:
    """The patient withdraws the request: the ticket closes and the assistant resumes (D4)."""
    with engine.begin() as conn:
        handoff = _open_handoff(conn, account_id, lock=True)
        if handoff is None:
            raise NoOpenHandoff
        _close(conn, handoff.id, now, "patient_never_mind")
        write_audit(
            conn,
            actor=f"account:{account_id}",
            action="handoff.never_mind",
            entity="handoff",
            entity_id=handoff.id,
            at=now,
        )


def _close(conn: Connection, handoff_id: int, now: datetime, outcome: str) -> None:
    conn.execute(
        text(
            "UPDATE handoffs SET status = 'closed', closed_at = :now, outcome = :outcome "
            "WHERE id = :id"
        ),
        {"now": now, "outcome": outcome, "id": handoff_id},
    )


def _message_view(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "sender": row.sender,
        "body": row.body,
        "created_at": utc_iso(row.created_at),
    }


def post_patient_message(engine: Engine, account_id: int, now: datetime, body: str) -> dict:
    """A patient message while a ticket is open goes to the staff inbox, and counts as activity."""
    with engine.begin() as conn:
        handoff = _open_handoff(conn, account_id, lock=True)
        if handoff is None:
            raise NoOpenHandoff
        row = conn.execute(
            text(
                "INSERT INTO handoff_messages (handoff_id, sender, body, created_at) "
                "VALUES (:h, 'patient', :body, :now) RETURNING *"
            ),
            {"h": handoff.id, "body": body, "now": now},
        ).one()
        conn.execute(
            text("UPDATE handoffs SET last_patient_activity_at = :now WHERE id = :id"),
            {"now": now, "id": handoff.id},
        )
    return _message_view(row)


def patient_messages(engine: Engine, account_id: int) -> list[dict[str, Any]]:
    """The thread of the account's open ticket, oldest first."""
    with engine.connect() as conn:
        handoff = _open_handoff(conn, account_id)
        if handoff is None:
            return []
        rows = conn.execute(
            text("SELECT * FROM handoff_messages WHERE handoff_id = :h ORDER BY id"),
            {"h": handoff.id},
        ).all()
    return [_message_view(row) for row in rows]


def _consents_to_sms(account: Any) -> bool:
    return account.notification_channel == "sms" and account.consent_flags.get("sms") is True


def _chat_is_open(conn: Connection, account_id: int, now: datetime) -> bool:
    """The patient's chat is open while a session is within its idle timeout and hard cap."""
    return bool(
        conn.execute(
            text(
                "SELECT 1 FROM patient_sessions WHERE account_id = :a "
                "AND last_seen_at > :idle AND created_at > :cap LIMIT 1"
            ),
            {"a": account_id, "idle": now - IDLE_TIMEOUT, "cap": now - HARD_CAP},
        ).scalar_one_or_none()
    )


def staff_reply(
    engine: Engine,
    settings: Settings,
    sms: SmsProvider,
    metrics: Metrics,
    *,
    staff_user_id: int,
    staff_branch_id: int | None,
    handoff_id: int,
    now: datetime,
    body: str,
) -> dict[str, Any]:
    """Add a staff reply to a ticket of the staff member's own branch.

    The first reply sets ``first_response_at`` and records the metric. If the patient's chat is
    not open and they consented to SMS, a content-free nudge goes out; the reply text itself is
    never sent by SMS (D32).
    """
    with engine.begin() as conn:
        handoff = conn.execute(
            text("SELECT * FROM handoffs WHERE id = :id AND branch_id = :b FOR UPDATE"),
            {"id": handoff_id, "b": staff_branch_id},
        ).one_or_none()
        if handoff is None:
            raise HandoffNotFound
        if handoff.status == "closed":
            raise HandoffClosed
        row = conn.execute(
            text(
                "INSERT INTO handoff_messages "
                "(handoff_id, sender, staff_user_id, body, created_at) "
                "VALUES (:h, 'staff', :u, :body, :now) RETURNING *"
            ),
            {"h": handoff.id, "u": staff_user_id, "body": body, "now": now},
        ).one()
        first_reply = handoff.first_response_at is None
        if first_reply:
            conn.execute(
                text("UPDATE handoffs SET first_response_at = :now WHERE id = :id"),
                {"now": now, "id": handoff.id},
            )
        write_audit(
            conn,
            actor=f"user:{staff_user_id}",
            action="handoff.staff_reply",
            entity="handoff",
            entity_id=handoff.id,
            at=now,
            after={"first_reply": first_reply},
        )
        account = conn.execute(
            text(
                "SELECT phone, notification_channel, consent_flags FROM patient_accounts "
                "WHERE id = :a"
            ),
            {"a": handoff.account_id},
        ).one()
        nudge_to = (
            account.phone
            if account.phone is not None
            and _consents_to_sms(account)
            and not _chat_is_open(conn, handoff.account_id, now)
            else None
        )
    if nudge_to is not None:
        # Sent after the reply has committed, so a slow or failing provider never holds the
        # ticket row or loses the reply.
        status = _send_nudge(sms, settings, nudge_to)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO notifications (account_id, type, channel, status, sent_at) "
                    "VALUES (:a, 'handoff_reply', 'sms', :status, :sent_at)"
                ),
                {
                    "a": handoff.account_id,
                    "status": status,
                    "sent_at": now if status == "sent" else None,
                },
            )
    if first_reply:
        metrics.inc("handoff_first_response")
        metrics.inc(
            "handoff_first_response_seconds", int((now - handoff.opened_at).total_seconds())
        )
    return _message_view(row)


def _send_nudge(sms: SmsProvider, settings: Settings, phone: str) -> str:
    try:
        sms.send(phone, render("handoff_nudge", link=settings.chat_url))
    except Exception:
        log.warning("handoff reply nudge could not be sent")  # never log the number or the text
        return "failed"
    return "sent"


def close_silent_handoffs(engine: Engine, now: datetime, silent_hours: int = 24) -> int:
    """Close tickets after 24 hours of patient silence (D32). Returns how many closed.

    An urgent ticket waits for staff acknowledgement before it can auto-close (D52); once staff
    acknowledge it, it closes after 24 hours of silence like any other.
    """
    with engine.begin() as conn:
        ids = (
            conn.execute(
                text(
                    "SELECT id FROM handoffs WHERE status <> 'closed' "
                    "AND reason_code <> 'deletion_requested' "
                    "AND (priority <> 'urgent' OR urgent_acknowledged_at IS NOT NULL) "
                    "AND last_patient_activity_at <= :cutoff ORDER BY id FOR UPDATE"
                ),
                {"cutoff": now - timedelta(hours=silent_hours)},
            )
            .scalars()
            .all()
        )
        for handoff_id in ids:
            _close(conn, handoff_id, now, "auto_closed")
            write_audit(
                conn,
                actor="system",
                action="handoff.auto_close",
                entity="handoff",
                entity_id=handoff_id,
                at=now,
                after={"outcome": "auto_closed"},
            )
        ids += _close_finished_deletion_tickets(conn, now)
    return len(ids)


def _close_finished_deletion_tickets(conn: Connection, now: datetime) -> list[int]:
    """A deletion placeholder stays until its appointment is over or no longer confirmed."""
    ids = (
        conn.execute(
            text(
                "SELECT h.id FROM handoffs h LEFT JOIN appointments a ON a.id = h.appointment_id "
                "WHERE h.status <> 'closed' AND h.reason_code = 'deletion_requested' "
                "AND (a.id IS NULL OR a.status <> 'confirmed' OR a.start_at <= :now) "
                "ORDER BY h.id FOR UPDATE OF h"
            ),
            {"now": now},
        )
        .scalars()
        .all()
    )
    for handoff_id in ids:
        _close(conn, handoff_id, now, "appointment_over")
        write_audit(
            conn,
            actor="system",
            action="handoff.auto_close",
            entity="handoff",
            entity_id=handoff_id,
            at=now,
            after={"outcome": "appointment_over"},
        )
    return list(ids)


def emergency_card(branch: Any) -> dict[str, Any]:
    """The server-authored emergency guidance shown on every urgent message: 112 or 108 plus the
    branch's emergency contact (D20). It gives no medical advice."""
    return {
        "emergency_line": EMERGENCY_LINE,
        "branch_emergency_contact": branch.emergency_contact,
        "branch_phone": branch.phone,
        "message": (
            f"If this is an emergency, call {EMERGENCY_LINE} now. You can also call the "
            f"branch emergency contact on {branch.emergency_contact}."
        ),
    }


def escalate_urgent(
    engine: Engine,
    sms: SmsProvider,
    metrics: Metrics,
    account_id: int,
    now: datetime,
    *,
    branch_id: int | None,
    reason_code: str = "urgent",
    source_agent: str = "orchestrator",
    summary: str | None = URGENT_SUMMARY,
    update_summary: bool = False,
    message: str | None = None,
) -> UrgentResult:
    """Escalate the account's one ticket to urgent, in place (D52).

    The ticket is opened if none is, or raised if one is; it never gets a second. ``message`` is
    the triggering message: it joins the thread, so staff see it. ``summary`` goes on a new
    ticket; an open one keeps its own unless ``update_summary`` is set.

    The first escalation of a ticket is the escalation event and sends one alert to the branch
    emergency contact at once, whatever the desk hours; repeat urgent messages only add to the
    thread. The escalation commits with the alert marked 'pending', then the alert is sent and
    marked 'sent' or 'failed'. A 'failed' alert, or a 'pending' one older than
    URGENT_ALERT_PENDING_RETRY_SECONDS (the process died before the status write), is retried by
    the next urgent message. Delivery is at-least-once: a rare duplicate alert is accepted, a
    silent loss is not. The emergency card comes back every time.
    """
    with engine.begin() as conn:
        result = _open_or_update(
            conn,
            account_id,
            now,
            branch_id=branch_id,
            reason_code=reason_code,
            source_agent=source_agent,
            summary=summary,
            priority="urgent",
            keep_summary=not update_summary,  # by default an open ticket keeps its own summary
        )
        handoff_id = result.handoff["id"]
        if message is not None:
            conn.execute(
                text(
                    "INSERT INTO handoff_messages (handoff_id, sender, body, created_at) "
                    "VALUES (:h, 'patient', :body, :now)"
                ),
                {"h": handoff_id, "body": message, "now": now},
            )
        row = conn.execute(
            text("SELECT * FROM handoffs WHERE id = :id FOR UPDATE"), {"id": handoff_id}
        ).one()
        branch = _branch(conn, row.branch_id)
        escalated = row.urgent_escalated_at is None
        if escalated:
            conn.execute(
                text(
                    "UPDATE handoffs SET urgent_escalated_at = :now, "
                    "urgent_alert_status = 'pending' WHERE id = :id"
                ),
                {"now": now, "id": handoff_id},
            )
            write_audit(
                conn,
                actor=f"account:{account_id}",
                action="handoff.urgent_escalate",
                entity="handoff",
                entity_id=handoff_id,
                at=now,
                after={"branch_id": branch.id, "queued": row.queued_for is not None},
            )
        needs_alert = (
            escalated
            or row.urgent_alert_status == "failed"
            or (
                row.urgent_alert_status == "pending"
                and now - row.urgent_escalated_at
                >= timedelta(seconds=URGENT_ALERT_PENDING_RETRY_SECONDS)
            )
        )
    if escalated:
        metrics.inc("handoff_urgent_escalation")
    if needs_alert:
        # Sent after the ticket has committed, so a slow or failing provider never holds the
        # ticket row or loses the patient's message.
        status = _send_alert(sms, branch)
        with engine.begin() as conn:
            # Never regress 'sent': a slow request whose send fails must not undo a retry's success.
            conn.execute(
                text(
                    "UPDATE handoffs SET urgent_alert_status = :s "
                    "WHERE id = :id AND urgent_alert_status IN ('pending', 'failed')"
                ),
                {"s": status, "id": handoff_id},
            )
    return UrgentResult(
        result.created,
        escalated,
        _handoff_view(row),
        result.desk,
        emergency_card(branch),
    )


def _send_alert(sms: SmsProvider, branch: Any) -> str:
    try:
        sms.send(branch.emergency_contact, render("urgent_alert", branch=branch.name))
    except Exception:
        log.warning("urgent alert could not be sent")  # never log the number or any text
        return "failed"
    return "sent"


DELETION_PLACEHOLDER = "Deletion requested, handle manually"


def _staff_handoff_view(row: Any) -> dict[str, Any]:
    return {
        **_handoff_view(row),
        "appointment_id": row.appointment_id,
        "placeholder": DELETION_PLACEHOLDER if row.reason_code == "deletion_requested" else None,
        "urgent_acknowledged": row.urgent_acknowledged_at is not None,
        "urgent_acknowledged_at": (
            None if row.urgent_acknowledged_at is None else utc_iso(row.urgent_acknowledged_at)
        ),
    }


def staff_inbox(engine: Engine, staff_branch_id: int | None) -> list[dict[str, Any]]:
    """The open tickets of the staff member's own branch, urgent first, then the oldest.

    The list names tickets and carries no summary or message text; text is only in the one
    ticket view, which is audited.
    """
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT * FROM handoffs WHERE branch_id = :b AND status <> 'closed' "
                "ORDER BY (priority = 'urgent') DESC, opened_at, id"
            ),
            {"b": staff_branch_id},
        ).all()
    return [_staff_handoff_view(row) for row in rows]


def staff_view_ticket(
    engine: Engine,
    *,
    staff_user_id: int,
    staff_branch_id: int | None,
    handoff_id: int,
    now: datetime,
) -> dict[str, Any]:
    """One ticket of the staff member's own branch: the summary plus the last 10 messages.

    This is the only way staff reach a conversation. There is no search and no paging, and the
    view is audited in the same transaction as the read, with a count and no text (D33).
    """
    with engine.begin() as conn:
        handoff = conn.execute(
            text("SELECT * FROM handoffs WHERE id = :id AND branch_id = :b"),
            {"id": handoff_id, "b": staff_branch_id},
        ).one_or_none()
        if handoff is None:
            raise HandoffNotFound
        latest = conn.execute(
            text(
                "SELECT * FROM (SELECT * FROM handoff_messages WHERE handoff_id = :h "
                "ORDER BY id DESC LIMIT :n) AS latest ORDER BY id"
            ),
            {"h": handoff.id, "n": STAFF_VIEW_MESSAGES},
        ).all()
        write_audit(
            conn,
            actor=f"user:{staff_user_id}",
            action="handoff.staff_view",
            entity="handoff",
            entity_id=handoff.id,
            at=now,
            after={"messages_shown": len(latest)},
        )
    return {
        "handoff": {**_staff_handoff_view(handoff), "summary": handoff.summary},
        "messages": [_message_view(row) for row in latest],
    }


def acknowledge_urgent(
    engine: Engine,
    *,
    staff_user_id: int,
    staff_branch_id: int | None,
    handoff_id: int,
    now: datetime,
) -> dict[str, Any]:
    """Staff acknowledge an urgent ticket of their own branch. Until then it cannot auto-close
    (D52). The first acknowledgement stands; repeating it changes nothing."""
    with engine.begin() as conn:
        handoff = conn.execute(
            text("SELECT * FROM handoffs WHERE id = :id AND branch_id = :b FOR UPDATE"),
            {"id": handoff_id, "b": staff_branch_id},
        ).one_or_none()
        if handoff is None:
            raise HandoffNotFound
        if handoff.status == "closed":
            raise HandoffClosed
        if handoff.priority != "urgent":
            raise NotUrgent
        if handoff.urgent_acknowledged_at is None:
            handoff = conn.execute(
                text(
                    "UPDATE handoffs SET urgent_acknowledged_at = :now, "
                    "urgent_acknowledged_by = :u WHERE id = :id RETURNING *"
                ),
                {"now": now, "u": staff_user_id, "id": handoff.id},
            ).one()
            write_audit(
                conn,
                actor=f"user:{staff_user_id}",
                action="handoff.urgent_acknowledge",
                entity="handoff",
                entity_id=handoff.id,
                at=now,
            )
    return _staff_handoff_view(handoff)
