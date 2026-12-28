"""Reschedule and cancel an appointment with pending actions (plan sections 9.3, 9.4; D11, D19).

A staged reschedule or cancel is a row in ``pending_actions``. Nothing about the appointment
changes until the patient presses Confirm, and only the backend applies it.

* A reschedule reserves the new time for ``staged_request_minutes`` (10 by default), the same
  way a booking hold does (``bookings._reserve``). The original appointment is untouched until
  Confirm swaps it, in one transaction.
* A cancel reserves nothing; it just waits ``staged_request_minutes`` for Confirm.
* Neither offers "Hold again": a lapsed request is simply gone and the appointment is as it was.

Locking follows the order written in ``bookings._lock_doctor``: the patient account, then the
doctor, then the pending_actions row, and the appointment row last. Staging a cancel is the one
path that takes no doctor lock (it reserves nothing); see ``bookings._lock_doctor``.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from app import bookings
from app.audit import write_audit
from app.bookings import (
    REMINDER_LEAD,
    Confirmation,
    InvalidSlotToken,
    PendingAction,
    PendingActionExists,
    PendingActionNotFound,
    SlotUnavailable,
    _build,
    _expire_lapsed,
    _load,
    _load_locked,
    _lock_account,
    _still_offers,
)
from app.catalog import policy_value
from app.slot_tokens import verify_slot_token
from app.waitlist import FreedTime

__all__ = [
    "AppointmentNotFound",
    "InvalidSlotToken",
    "NotChangeable",
    "PendingActionExists",
    "PendingActionNotFound",
    "RescheduleLimitReached",
    "SlotUnavailable",
    "confirm_change",
    "discard_change",
    "request_cancel",
    "request_reschedule",
]

KINDS = ("reschedule", "cancel")


class AppointmentNotFound(Exception):
    """No such appointment in this account (the same answer for someone else's)."""


class NotChangeable(Exception):
    """The appointment has started or is no longer confirmed."""


class RescheduleLimitReached(Exception):
    """The appointment was already rescheduled ``max_reschedules`` times."""


def is_changeable(appointment: Any, now: datetime) -> bool:
    """Only a confirmed appointment that has not started can be rescheduled or cancelled."""
    return appointment.status == "confirmed" and appointment.start_at > now


def _own_appointment(conn: Connection, account_id: int, appointment_id: int, now: datetime) -> Any:
    row = conn.execute(
        text(
            "SELECT id, profile_id, doctor_id, service_id, start_at, status, reschedule_count "
            "FROM appointments WHERE id = :id AND account_id = :a"
        ),
        {"id": appointment_id, "a": account_id},
    ).one_or_none()
    if row is None:
        raise AppointmentNotFound
    if not is_changeable(row, now):
        raise NotChangeable
    return row


def _max_reschedules(conn: Connection) -> int:
    return int(policy_value(conn, "max_reschedules"))


# ---- staging ----


def request_reschedule(
    engine: Engine,
    *,
    secret: str,
    session_id: int,
    account_id: int,
    appointment_id: int,
    slot_token: str,
    now: datetime,
) -> PendingAction:
    """Stage a move to a new time. The original appointment is not touched.

    Raises ``AppointmentNotFound``, ``NotChangeable`` (started or not confirmed),
    ``RescheduleLimitReached``, ``InvalidSlotToken``, ``PendingActionExists`` or
    ``SlotUnavailable`` (including a time for a different service).
    """
    claims = verify_slot_token(secret, str(session_id), slot_token, now=now)
    with engine.begin() as conn:
        _lock_account(conn, account_id)
        appointment = _own_appointment(conn, account_id, appointment_id, now)
        if appointment.reschedule_count >= _max_reschedules(conn):
            raise RescheduleLimitReached
        if claims.service_id != appointment.service_id:
            raise SlotUnavailable
        return bookings._reserve(
            conn,
            secret=secret,
            account_id=account_id,
            profile_id=appointment.profile_id,
            doctor_id=claims.doctor_id,
            service_id=appointment.service_id,
            start_at=claims.start_at,
            now=now,
            kind="reschedule",
            appointment_id=appointment_id,
        )


def request_cancel(
    engine: Engine, *, account_id: int, appointment_id: int, now: datetime
) -> PendingAction:
    """Stage a cancellation. Nothing is reserved and the appointment is untouched.

    Cancelling is allowed up to the moment the appointment starts. Raises ``AppointmentNotFound``,
    ``NotChangeable`` or ``PendingActionExists``.
    """
    with engine.begin() as conn:
        _lock_account(conn, account_id)
        appointment = _own_appointment(conn, account_id, appointment_id, now)
        _expire_lapsed(conn, now, account_id=account_id)
        live = conn.execute(
            text(
                "SELECT id FROM pending_actions WHERE account_id = :a AND status = 'pending' "
                "AND expires_at > :now"
            ),
            {"a": account_id, "now": now},
        ).scalar_one_or_none()
        if live is not None:
            raise PendingActionExists(live)
        minutes = float(policy_value(conn, "staged_request_minutes"))
        try:
            with conn.begin_nested():
                pending_id = conn.execute(
                    text(
                        "INSERT INTO pending_actions (account_id, profile_id, type, "
                        "appointment_id, doctor_id, service_id, status, expires_at, created_at) "
                        "VALUES (:a, :p, 'cancel', :ap, :d, :s, 'pending', :exp, :now) "
                        "RETURNING id"
                    ),
                    {
                        "a": account_id,
                        "p": appointment.profile_id,
                        "ap": appointment_id,
                        "d": appointment.doctor_id,
                        "s": appointment.service_id,
                        "exp": now + timedelta(minutes=minutes),
                        "now": now,
                    },
                ).scalar_one()
        except IntegrityError:
            raise PendingActionExists(None) from None
        return _build(
            conn, _load(conn, pending_id, account_id, now, kind="cancel"), account_id, now
        )


# ---- confirming and discarding ----


def _kind_of(conn: Connection, pending_id: int, account_id: int, now: datetime) -> str:
    """The type of one of this account's staged requests (read before any row lock is taken)."""
    kind = conn.execute(
        text("SELECT type FROM pending_actions WHERE id = :id AND account_id = :a"),
        {"id": pending_id, "a": account_id},
    ).scalar_one_or_none()
    if kind not in KINDS:
        raise PendingActionNotFound
    return kind


def _message(outcome: str, kind: str, pending: PendingAction) -> str:
    verb = "rescheduled" if kind == "reschedule" else "cancelled"
    if outcome == "confirmed" and kind == "cancel":
        return f"Your appointment with {pending.doctor_name} on {pending.label} has been cancelled."
    if outcome == "confirmed":
        return f"Your appointment is rescheduled to {pending.label} with {pending.doctor_name}."
    if outcome == "expired":
        return (
            f"That request was not confirmed in time, so your appointment has not been {verb}. "
            "It is exactly as it was."
        )
    if outcome == "slot_taken":
        return (
            f"Sorry, {pending.label} is no longer available. Your appointment has not been "
            "changed. Please choose another time."
        )
    if outcome == "not_allowed":
        return f"This appointment can no longer be {verb}, so it has been left as it is."
    return f"That request was discarded, so your appointment has not been {verb}."


def _result(
    conn: Connection,
    outcome: str,
    kind: str,
    pending_id: int,
    account_id: int,
    now: datetime,
    **extra: Any,
) -> Confirmation:
    pending = _build(conn, _load(conn, pending_id, account_id, now, kind=kind), account_id, now)
    return Confirmation(outcome, _message(outcome, kind, pending), pending, **extra)


def _void(conn: Connection, pending_id: int) -> None:
    conn.execute(
        text("UPDATE pending_actions SET status = 'expired' WHERE id = :id AND status = 'pending'"),
        {"id": pending_id},
    )


def confirm_change(
    engine: Engine, *, account_id: int, pending_id: int, now: datetime
) -> Confirmation:
    """The Confirm button for a staged reschedule or cancel (host-only, in no agent's tool list).

    Pressing it twice gives the same answer. A request that lapsed, or whose appointment has
    started or whose new time is no longer available, changes nothing. Raises
    ``PendingActionNotFound``.
    """
    with engine.begin() as conn:
        _lock_account(conn, account_id)
        kind = _kind_of(conn, pending_id, account_id, now)
        row = _load_locked(conn, pending_id, account_id, now, kind=kind)
        appointment_id = row.appointment_id
        if row.status == "confirmed":
            return _result(
                conn,
                "confirmed",
                kind,
                pending_id,
                account_id,
                now,
                appointment_id=appointment_id,
                already_confirmed=True,
            )
        if row.status == "discarded":
            return _result(conn, "discarded", kind, pending_id, account_id, now)
        if row.status != "pending" or row.expires_at <= now:
            _void(conn, pending_id)
            return _result(conn, "expired", kind, pending_id, account_id, now)

        appointment = conn.execute(
            text(
                "SELECT id, status, start_at, end_at, doctor_id, service_id, branch_id, "
                "reschedule_count FROM appointments WHERE id = :id FOR UPDATE"
            ),
            {"id": appointment_id},
        ).one_or_none()
        allowed = (
            appointment is not None
            and is_changeable(appointment, now)
            and (kind == "cancel" or appointment.reschedule_count < _max_reschedules(conn))
        )
        if not allowed:
            _void(conn, pending_id)
            return _result(conn, "not_allowed", kind, pending_id, account_id, now)

        if kind == "cancel":
            _apply_cancel(conn, row, appointment, account_id, now)
        elif not _apply_reschedule(conn, row, appointment, account_id, now):
            _void(conn, pending_id)
            return _result(conn, "slot_taken", kind, pending_id, account_id, now)
        conn.execute(
            text("UPDATE pending_actions SET status = 'confirmed' WHERE id = :id"),
            {"id": pending_id},
        )
        freed = None
        if not _still_taken(kind, row, appointment):
            freed = FreedTime(
                branch_id=appointment.branch_id,
                doctor_id=appointment.doctor_id,
                service_id=appointment.service_id,
                start_at=appointment.start_at,
                end_at=appointment.end_at,
                except_account_id=account_id,
            )
        return _result(
            conn,
            "confirmed",
            kind,
            pending_id,
            account_id,
            now,
            appointment_id=appointment_id,
            freed=freed,
        )


def _still_taken(kind: str, pending: Any, appointment: Any) -> bool:
    """Whether the appointment's old time stays booked after the change is applied.

    Only a reschedule to the same doctor at a time that overlaps the old one keeps it taken; then
    the old time must not be offered to the waitlist as freed.
    """
    return (
        kind == "reschedule"
        and pending.doctor_id == appointment.doctor_id
        and pending.start_at < appointment.end_at
        and appointment.start_at < pending.end_at
    )


def _apply_cancel(
    conn: Connection, pending: Any, appointment: Any, account_id: int, now: datetime
) -> None:
    conn.execute(
        text("UPDATE appointments SET status = 'cancelled' WHERE id = :id"),
        {"id": appointment.id},
    )
    _drop_reminders(conn, appointment.id)
    write_audit(
        conn,
        actor=f"account:{account_id}",
        action="appointment.cancelled",
        entity="appointment",
        entity_id=appointment.id,
        at=now,
        before={
            "status": "confirmed",
            "start_at": appointment.start_at.astimezone(UTC).isoformat(),
        },
        after={"status": "cancelled", "pending_action_id": pending.id},
    )


def _apply_reschedule(
    conn: Connection, pending: Any, appointment: Any, account_id: int, now: datetime
) -> bool:
    """Move the appointment to the staged time. False, with nothing changed, if the new doctor no
    longer offers the service, their branch is no longer active or the database refuses the new
    time; the savepoint then leaves the original appointment as it was."""
    if not _still_offers(conn, pending.doctor_id, appointment.service_id):
        return False
    try:
        with conn.begin_nested():
            conn.execute(
                text(
                    "UPDATE appointments SET doctor_id = :d, branch_id = :b, start_at = :start, "
                    "end_at = :end, reschedule_count = reschedule_count + 1 WHERE id = :id"
                ),
                {
                    "d": pending.doctor_id,
                    "b": conn.execute(
                        text("SELECT branch_id FROM doctors WHERE id = :d"),
                        {"d": pending.doctor_id},
                    ).scalar_one(),
                    "start": pending.start_at,
                    "end": pending.end_at,
                    "id": appointment.id,
                },
            )
    except IntegrityError:
        return False
    _drop_reminders(conn, appointment.id)
    due = pending.start_at - REMINDER_LEAD
    if due > now:
        conn.execute(
            text(
                "INSERT INTO notifications (account_id, type, channel, status, appointment_id, "
                "due_at) VALUES (:a, 'reminder_24h', 'sms', 'scheduled', :ap, :due)"
            ),
            {"a": account_id, "ap": appointment.id, "due": due},
        )
    write_audit(
        conn,
        actor=f"account:{account_id}",
        action="appointment.rescheduled",
        entity="appointment",
        entity_id=appointment.id,
        at=now,
        before={
            "start_at": appointment.start_at.astimezone(UTC).isoformat(),
            "end_at": appointment.end_at.astimezone(UTC).isoformat(),
            "doctor_id": appointment.doctor_id,
            "reschedule_count": appointment.reschedule_count,
        },
        after={
            "start_at": pending.start_at.astimezone(UTC).isoformat(),
            "end_at": pending.end_at.astimezone(UTC).isoformat(),
            "doctor_id": pending.doctor_id,
            "pending_action_id": pending.id,
            "reschedule_count": appointment.reschedule_count + 1,
        },
    )
    return True


def _drop_reminders(conn: Connection, appointment_id: int) -> None:
    conn.execute(
        text(
            "UPDATE notifications SET status = 'cancelled' "
            "WHERE appointment_id = :ap AND status = 'scheduled'"
        ),
        {"ap": appointment_id},
    )


def discard_change(
    engine: Engine, *, account_id: int, pending_id: int, now: datetime
) -> PendingAction:
    """Discard a staged request. The reserved time, if any, is released at once and the
    appointment is untouched. A request that is already gone is returned as it is."""
    with engine.begin() as conn:
        _lock_account(conn, account_id)
        kind = _kind_of(conn, pending_id, account_id, now)
        row = _load_locked(conn, pending_id, account_id, now, kind=kind)
        if row.status == "pending":
            lapsed = row.expires_at <= now
            conn.execute(
                text("UPDATE pending_actions SET status = :s WHERE id = :id"),
                {"s": "expired" if lapsed else "discarded", "id": pending_id},
            )
            if not lapsed:
                write_audit(
                    conn,
                    actor=f"account:{account_id}",
                    action=f"{kind}.discarded",
                    entity="pending_action",
                    entity_id=pending_id,
                    at=now,
                    before={"status": "pending"},
                    after={"status": "discarded"},
                )
        return _build(conn, _load(conn, pending_id, account_id, now, kind=kind), account_id, now)
