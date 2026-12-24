"""Hold and confirm a booking with pending actions (plan sections 6, 7, 8.5 and 9.2; D11, D19, D29).

A hold is a booking row in ``pending_actions``. It reserves the time for ``hold_minutes`` (5 by
default) and is the only thing between "the patient picked a time" and "the clinic booked it".
Only the backend turns a hold into an appointment, and only when the patient presses Confirm.

Postgres is authoritative; Redis is never read here, so flushing it loses nothing. Three layers
keep a time from being booked twice:

1. every write takes row locks in one order, the patient account first, then the doctor, then
   pending_actions rows, so writes for one account and for one doctor are serialized and the
   checks below cannot race;
2. a hold re-checks the time against the availability engine (the same rules a patient saw:
   working hours, time off, appointments, other holds, buffers, notice and window);
3. the database refuses overlapping appointments and overlapping live holds for one doctor, and
   a second pending action for one account. These constraints are the final authority.

Expiry is checked on every read (``expires_at``), and the cleanup job marks lapsed rows. A
lapsed row still says ``pending`` until then, so a new hold first marks lapsed rows for the same
account and doctor as expired.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from app import availability
from app.audit import write_audit
from app.availability import _label as full_date_label
from app.catalog import NotFoundError, policy_value
from app.profiles import GuardianConsentRequired, ProfileNotFound, get_profile
from app.slot_tokens import InvalidSlotToken, verify_slot_token
from app.timeutil import to_branch_time

REMINDER_LEAD = timedelta(hours=24)

__all__ = [
    "Confirmation",
    "GuardianConsentRequired",
    "HoldAgainNotAllowed",
    "InvalidSlotToken",
    "PendingAction",
    "PendingActionExists",
    "PendingActionNotFound",
    "ProfileNotFound",
    "SlotUnavailable",
    "confirm_booking",
    "current_pending_action",
    "expire_pending_actions",
    "hold_again",
    "hold_slot",
    "release_hold",
]


class SlotUnavailable(Exception):
    """The time is not open any more (taken, held, off, or outside the booking rules)."""


class PendingActionExists(Exception):
    """The account already has a hold or staged request waiting (one per account, D19)."""

    def __init__(self, pending_action_id: int | None):
        super().__init__("a pending action already exists")
        self.pending_action_id = pending_action_id


class PendingActionNotFound(Exception):
    """No such booking hold in this account (the same answer for someone else's)."""


class HoldAgainNotAllowed(Exception):
    """Only a hold that lapsed can be held again."""


@dataclass(frozen=True)
class PendingAction:
    id: int
    type: str
    status: str
    profile_id: int
    profile_label: str
    branch_id: int
    doctor_id: int
    doctor_name: str
    service_id: int
    service_name: str
    start_at: datetime
    end_at: datetime
    expires_at: datetime
    label: str  # the full date and time in branch time
    appointment_id: int | None


@dataclass(frozen=True)
class Confirmation:
    """The result of pressing Confirm. ``outcome`` is one of:

    ``confirmed``    the appointment exists (``already_confirmed`` when it was pressed twice);
    ``hold_expired`` the hold lapsed but the same time is still open, so "Hold again" is offered;
    ``slot_taken``   the time is gone, or the doctor, branch or service is no longer on
                     offer; nothing was booked and no other time is offered;
    ``discarded``    the patient had already discarded the hold.

    ``message`` is server-authored text; the model never paraphrases it (gate 7).
    """

    outcome: str
    message: str
    pending_action: PendingAction
    appointment_id: int | None = None
    already_confirmed: bool = False
    freed: Any = None  # a ``waitlist.FreedTime`` when a cancel or reschedule opened a time

    @property
    def hold_again_available(self) -> bool:
        return self.outcome == "hold_expired"


# ---- reading ----

_SELECT = (
    "SELECT p.id, p.type, p.status, p.profile_id, p.service_id, p.doctor_id, "
    # A cancel reserves nothing, so it has no time of its own: it shows the appointment's.
    "COALESCE(p.start_at, a.start_at) AS start_at, COALESCE(p.end_at, a.end_at) AS end_at, "
    "p.expires_at, p.appointment_id, d.display_name AS doctor_name, "
    "d.branch_id, b.timezone, s.name AS service_name "
    "FROM pending_actions p JOIN doctors d ON d.id = p.doctor_id "
    "LEFT JOIN appointments a ON a.id = p.appointment_id "
    "JOIN branches b ON b.id = d.branch_id JOIN services s ON s.id = p.service_id "
)


def _build(conn: Connection, row: Any, account_id: int, now: datetime) -> PendingAction:
    return PendingAction(
        id=row.id,
        type=row.type,
        status=row.status,
        profile_id=row.profile_id,
        profile_label=get_profile(conn, account_id, row.profile_id, now).label,
        branch_id=row.branch_id,
        doctor_id=row.doctor_id,
        doctor_name=row.doctor_name,
        service_id=row.service_id,
        service_name=row.service_name,
        start_at=row.start_at,
        end_at=row.end_at,
        expires_at=row.expires_at,
        label=full_date_label(to_branch_time(row.start_at, row.timezone)),
        appointment_id=row.appointment_id,
    )


def _load(
    conn: Connection,
    hold_id: int,
    account_id: int,
    now: datetime,
    *,
    lock: bool = False,
    kind: str = "booking",
) -> Any:
    row = conn.execute(
        text(
            _SELECT
            + "WHERE p.id = :id AND p.account_id = :a AND p.type = :kind"
            + (" FOR UPDATE OF p" if lock else "")
        ),
        {"id": hold_id, "a": account_id, "kind": kind},
    ).one_or_none()
    if row is None:
        raise PendingActionNotFound
    return row


def current_pending_action(
    conn: Connection, account_id: int, now: datetime
) -> PendingAction | None:
    """The account's live pending action (hold, reschedule or cancel). Any device sees it."""
    row = conn.execute(
        text(_SELECT + "WHERE p.account_id = :a AND p.status = 'pending' AND p.expires_at > :now"),
        {"a": account_id, "now": now},
    ).one_or_none()
    return None if row is None else _build(conn, row, account_id, now)


# ---- locking and expiry ----


def _lock_account(conn: Connection, account_id: int) -> None:
    """Serialize writes for one patient account across devices (gate 4)."""
    conn.execute(
        text("SELECT id FROM patient_accounts WHERE id = :a FOR UPDATE"), {"a": account_id}
    ).one()


def _lock_doctor(conn: Connection, doctor_id: int) -> int | None:
    """Serialize writes for one doctor. Returns the branch.

    Lock order: the account, then the doctor, then pending_actions rows. Every path that locks a
    doctor follows it. ``_reserve`` marks other accounts' lapsed rows expired while it holds the
    doctor, so a request that locks its own row first and the doctor second can deadlock with it
    (see ``_load_locked``).

    One path takes no doctor lock: ``changes.request_cancel`` takes the account lock and then
    marks this account's own lapsed row expired (it reserves nothing, so it needs no doctor).
    That cannot deadlock: an account has at most one pending row (the
    ``pending_actions_one_per_account`` index), so the only lock it can wait for is that one row,
    and while it waits it holds nothing but its own account lock, which another account's
    ``_reserve`` never asks for.
    """
    return conn.execute(
        text("SELECT branch_id FROM doctors WHERE id = :d FOR NO KEY UPDATE"), {"d": doctor_id}
    ).scalar_one_or_none()


def _load_locked(
    conn: Connection, hold_id: int, account_id: int, now: datetime, *, kind: str = "booking"
) -> Any:
    """Load a pending action FOR UPDATE, taking the doctor lock before the row lock.

    The row is read unlocked first only to learn its doctor. The account lock the caller holds
    already serializes this account's writes, and the only other writer, ``_expire_lapsed``, moves
    a lapsed row from pending to expired, so the locked re-read below is what the caller trusts.

    The doctor locked is the row's own doctor. For a reschedule to another doctor that is the new
    doctor, not the appointment's current one. That is enough: the move needs the new doctor's
    time held still, and the old doctor's appointment row is changed only under its own
    ``FOR UPDATE`` lock, so leaving the old doctor unlocked frees time but cannot double-book it.
    """
    doctor_id = _load(conn, hold_id, account_id, now, kind=kind).doctor_id
    _lock_doctor(conn, doctor_id)
    return _load(conn, hold_id, account_id, now, lock=True, kind=kind)


def _expire_lapsed(
    conn: Connection, now: datetime, *, account_id: int | None = None, doctor_id: int | None = None
) -> None:
    conn.execute(
        text(
            "UPDATE pending_actions SET status = 'expired' "
            "WHERE status = 'pending' AND expires_at <= :now "
            "AND (account_id = :a OR doctor_id = :d)"
        ),
        {"now": now, "a": account_id, "d": doctor_id},
    )


def expire_pending_actions(engine: Engine, now: datetime) -> int:
    """The cleanup job: mark lapsed pending actions as expired. Returns how many it marked.

    Reads already ignore a lapsed row, so this only keeps the table tidy and the reservation
    constraint free. Rows another transaction holds are skipped and picked up on the next run.
    """
    with engine.begin() as conn:
        return conn.execute(
            text(
                "UPDATE pending_actions SET status = 'expired' WHERE id IN ("
                "SELECT id FROM pending_actions WHERE status = 'pending' AND expires_at <= :now "
                "FOR UPDATE SKIP LOCKED)"
            ),
            {"now": now},
        ).rowcount


def _find_open_slot(
    conn: Connection,
    *,
    secret: str,
    now: datetime,
    branch_id: int,
    doctor_id: int,
    service_id: int,
    start_at: datetime,
    exclude_appointment_id: int | None = None,
) -> availability.OpenSlot | None:
    """Is this exact time still offered? The one availability engine answers, so the rules a
    hold applies are the rules the patient saw."""
    timezone = conn.execute(
        text("SELECT timezone FROM branches WHERE id = :b"), {"b": branch_id}
    ).scalar_one_or_none()
    if timezone is None:
        return None
    day = to_branch_time(start_at, timezone).date()
    try:
        result = availability.get_availability(
            conn,
            secret=secret,
            session_id="recheck",  # the tokens this call issues are thrown away
            now=now,
            branch_id=branch_id,
            service_id=service_id,
            date_from=day,
            date_to=day,
            doctor_id=doctor_id,
            limit=availability.MAX_LIMIT,
            exclude_appointment_id=exclude_appointment_id,
        )
    except NotFoundError:
        return None
    return next((slot for slot in result.slots if slot.start_at == start_at), None)


# ---- holding ----


def _constraint(error: IntegrityError) -> str | None:
    return getattr(getattr(error.orig, "diag", None), "constraint_name", None)


def _reserve(
    conn: Connection,
    *,
    secret: str,
    account_id: int,
    profile_id: int,
    doctor_id: int,
    service_id: int,
    start_at: datetime,
    now: datetime,
    kind: str = "booking",
    appointment_id: int | None = None,
) -> PendingAction:
    """Reserve a time for a booking hold or a staged reschedule (``kind``).

    A hold lives ``hold_minutes``; a staged reschedule lives ``staged_request_minutes``.
    """
    _lock_account(conn, account_id)
    branch_id = _lock_doctor(conn, doctor_id)
    if branch_id is None:
        raise SlotUnavailable
    _expire_lapsed(conn, now, account_id=account_id, doctor_id=doctor_id)
    live = conn.execute(
        text(
            "SELECT id FROM pending_actions WHERE account_id = :a AND status = 'pending' "
            "AND expires_at > :now"
        ),
        {"a": account_id, "now": now},
    ).scalar_one_or_none()
    if live is not None:
        raise PendingActionExists(live)

    slot = _find_open_slot(
        conn,
        secret=secret,
        now=now,
        branch_id=branch_id,
        doctor_id=doctor_id,
        service_id=service_id,
        start_at=start_at,
    )
    if slot is None:
        raise SlotUnavailable
    minutes = float(
        policy_value(conn, "hold_minutes" if kind == "booking" else "staged_request_minutes")
    )
    try:
        with conn.begin_nested():
            hold_id = conn.execute(
                text(
                    "INSERT INTO pending_actions (account_id, profile_id, type, appointment_id, "
                    "doctor_id, service_id, start_at, end_at, status, expires_at, created_at) "
                    "VALUES (:a, :p, :kind, :ap, :d, :s, :start, :end, 'pending', :exp, :now) "
                    "RETURNING id"
                ),
                {
                    "a": account_id,
                    "p": profile_id,
                    "kind": kind,
                    "ap": appointment_id,
                    "d": doctor_id,
                    "s": service_id,
                    "start": slot.start_at,
                    "end": slot.end_at,
                    "exp": now + timedelta(minutes=minutes),
                    "now": now,
                },
            ).scalar_one()
    except IntegrityError as error:
        if _constraint(error) == "pending_actions_one_per_account":
            raise PendingActionExists(None) from None
        raise SlotUnavailable from None
    return _build(conn, _load(conn, hold_id, account_id, now, kind=kind), account_id, now)


def hold_slot(
    engine: Engine,
    *,
    secret: str,
    session_id: int,
    account_id: int,
    slot_token: str,
    profile_id: int,
    now: datetime,
) -> PendingAction:
    """Hold a time for one of the account's profiles.

    Raises ``InvalidSlotToken`` (unknown, forged, expired or another session's token),
    ``ProfileNotFound`` (not this account's profile), ``GuardianConsentRequired``,
    ``PendingActionExists`` (one per account) or ``SlotUnavailable`` (taken in the meantime).
    The identity is the server session's, never the caller's say-so.
    """
    claims = verify_slot_token(secret, str(session_id), slot_token, now=now)
    with engine.begin() as conn:
        profile = get_profile(conn, account_id, profile_id, now)
        if profile.is_minor and profile.guardian_consent_at is None:
            raise GuardianConsentRequired
        return _reserve(
            conn,
            secret=secret,
            account_id=account_id,
            profile_id=profile_id,
            doctor_id=claims.doctor_id,
            service_id=claims.service_id,
            start_at=claims.start_at,
            now=now,
        )


def hold_again(
    engine: Engine, *, secret: str, account_id: int, hold_id: int, now: datetime
) -> PendingAction:
    """ "Hold again" after a hold lapsed: a new hold on the same time, if it is still open.

    It never books a different time. Raises ``PendingActionNotFound``, ``HoldAgainNotAllowed``,
    ``PendingActionExists`` or ``SlotUnavailable``.
    """
    with engine.begin() as conn:
        _lock_account(conn, account_id)
        old = _load_locked(conn, hold_id, account_id, now)
        if old.status == "pending" and old.expires_at > now:
            raise PendingActionExists(old.id)
        if old.status not in ("pending", "expired"):
            raise HoldAgainNotAllowed
        profile = get_profile(conn, account_id, old.profile_id, now)
        if profile.is_minor and profile.guardian_consent_at is None:
            raise GuardianConsentRequired
        return _reserve(
            conn,
            secret=secret,
            account_id=account_id,
            profile_id=old.profile_id,
            doctor_id=old.doctor_id,
            service_id=old.service_id,
            start_at=old.start_at,
            now=now,
        )


def release_hold(engine: Engine, *, account_id: int, hold_id: int, now: datetime) -> PendingAction:
    """Discard a hold. The time is released at once. Raises ``PendingActionNotFound``; a hold
    that is already gone (discarded or expired) is returned as it is."""
    with engine.begin() as conn:
        _lock_account(conn, account_id)
        row = _load(conn, hold_id, account_id, now, lock=True)
        if row.status == "pending":
            lapsed = row.expires_at <= now
            conn.execute(
                text("UPDATE pending_actions SET status = :s WHERE id = :id"),
                {"s": "expired" if lapsed else "discarded", "id": hold_id},
            )
            if not lapsed:
                write_audit(
                    conn,
                    actor=f"account:{account_id}",
                    action="hold.discarded",
                    entity="pending_action",
                    entity_id=hold_id,
                    at=now,
                    before={"status": "pending"},
                    after={"status": "discarded"},
                )
        return _build(conn, _load(conn, hold_id, account_id, now), account_id, now)


# ---- confirming ----


def _message(kind: str, pending: PendingAction) -> str:
    if kind == "confirmed":
        return f"Your appointment with {pending.doctor_name} is confirmed for {pending.label}."
    if kind == "hold_expired":
        return (
            f"Your hold on {pending.label} was released because it was not confirmed in time. "
            "That time is still open, so you can hold it again. Nothing has been booked."
        )
    if kind == "slot_taken":
        return (
            f"Sorry, {pending.label} is no longer available and nothing has been booked. "
            "Please choose another time."
        )
    return "That hold was discarded, so nothing has been booked."


def confirm_booking(
    engine: Engine, *, account_id: int, hold_id: int, now: datetime
) -> Confirmation:
    """The Confirm button (host-only; in no agent's tool list, plan section 7).

    Pressing it again returns the same appointment. A hold that has lapsed never rebooks: the
    patient is told, the same time is re-checked, and "Hold again" is offered if it is open.
    """
    with engine.begin() as conn:
        _lock_account(conn, account_id)
        row = _load_locked(conn, hold_id, account_id, now)
        if row.status == "confirmed":
            pending = _build(conn, row, account_id, now)
            return Confirmation(
                "confirmed",
                _message("confirmed", pending),
                pending,
                appointment_id=row.appointment_id,
                already_confirmed=True,
            )
        if row.status == "discarded":
            pending = _build(conn, row, account_id, now)
            return Confirmation("discarded", _message("discarded", pending), pending)

        if row.status == "pending" and row.expires_at > now:
            appointment_id = _book(conn, row, account_id, now)
            if appointment_id is not None:
                pending = _build(conn, _load(conn, hold_id, account_id, now), account_id, now)
                return Confirmation(
                    "confirmed",
                    _message("confirmed", pending),
                    pending,
                    appointment_id=appointment_id,
                )
            # Someone else's booking got in first, the service is no longer offered by the doctor
            # or the branch is no longer active: the hold is void.

        conn.execute(
            text(
                "UPDATE pending_actions SET status = 'expired' "
                "WHERE id = :id AND status = 'pending'"
            ),
            {"id": hold_id},
        )
        lapsed = not (row.status == "pending" and row.expires_at > now)
        still_open = (
            lapsed
            and _find_open_slot(
                conn,
                secret="",  # only the answer matters; the tokens it signs are thrown away
                now=now,
                branch_id=row.branch_id,
                doctor_id=row.doctor_id,
                service_id=row.service_id,
                start_at=row.start_at,
            )
            is not None
        )
        kind = "hold_expired" if still_open else "slot_taken"
        pending = _build(conn, _load(conn, hold_id, account_id, now), account_id, now)
        return Confirmation(kind, _message(kind, pending), pending)


def _still_offers(conn: Connection, doctor_id: int, service_id: int) -> bool:
    """Whether the doctor, their branch and the service are active and the doctor still offers
    the service.

    The caller holds the doctor lock, which every admin change to the doctor also takes, and this
    takes a share lock on the branch, which a deactivation waits for. So those parts of the answer
    stay true until the caller commits. Neither lock covers a change to the service row: a service
    retired at the same moment can still be booked.
    """
    return (
        conn.execute(
            text(
                "SELECT 1 FROM doctors d JOIN doctor_services ds ON ds.doctor_id = d.id "
                "JOIN services s ON s.id = ds.service_id "
                "JOIN branches b ON b.id = d.branch_id "
                "WHERE d.id = :d AND d.active AND s.id = :s AND s.active AND b.active "
                "FOR SHARE OF b"
            ),
            {"d": doctor_id, "s": service_id},
        ).one_or_none()
        is not None
    )


def _book(conn: Connection, hold: Any, account_id: int, now: datetime) -> int | None:
    """Turn a live hold into a confirmed appointment. None if the service is no longer offered by
    the doctor, their branch is no longer active or the database refuses the time."""
    if not _still_offers(conn, hold.doctor_id, hold.service_id):
        return None
    try:
        with conn.begin_nested():
            appointment_id = conn.execute(
                text(
                    "INSERT INTO appointments (account_id, profile_id, branch_id, doctor_id, "
                    "service_id, start_at, end_at, status, created_via) "
                    "VALUES (:a, :p, :b, :d, :s, :start, :end, 'confirmed', 'assistant') "
                    "RETURNING id"
                ),
                {
                    "a": account_id,
                    "p": hold.profile_id,
                    "b": hold.branch_id,
                    "d": hold.doctor_id,
                    "s": hold.service_id,
                    "start": hold.start_at,
                    "end": hold.end_at,
                },
            ).scalar_one()
    except IntegrityError:
        return None
    conn.execute(
        text(
            "UPDATE pending_actions SET status = 'confirmed', appointment_id = :ap WHERE id = :id"
        ),
        {"ap": appointment_id, "id": hold.id},
    )
    write_audit(
        conn,
        actor=f"account:{account_id}",
        action="booking.confirmed",
        entity="appointment",
        entity_id=appointment_id,
        at=now,
        after={
            "pending_action_id": hold.id,
            "profile_id": hold.profile_id,
            "doctor_id": hold.doctor_id,
            "service_id": hold.service_id,
            "start_at": hold.start_at.astimezone(UTC).isoformat(),
            "end_at": hold.end_at.astimezone(UTC).isoformat(),
            "created_via": "assistant",
        },
    )
    # The 24-hour reminder is a durable row, so a worker or Redis restart loses nothing. A
    # booking closer than 24 hours has no 24-hour reminder to send.
    due = hold.start_at - REMINDER_LEAD
    if due > now:
        conn.execute(
            text(
                "INSERT INTO notifications (account_id, type, channel, status, appointment_id, "
                "due_at) VALUES (:a, 'reminder_24h', 'sms', 'scheduled', :ap, :due)"
            ),
            {"a": account_id, "ap": appointment_id, "due": due},
        )
    return appointment_id
