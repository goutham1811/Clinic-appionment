"""Front-desk scheduling: time off, working hours, shifts, walk-in bookings, moving or cancelling
appointments, no-shows and completed visits (plan sections 6, 9.7, 9.9; D9, D36).

Every function takes the acting ``StaffSession`` and works inside that staff member's branch
only: a doctor or appointment of another branch is "not found", exactly like a missing one.
Staff edits write the same ``working_hours`` and ``time_off`` rows the availability engine reads,
so the assistant's next lookup sees them (nothing is cached).

D9: time off, working-hours and shift changes are refused while confirmed appointments would be
left stranded. The refusal carries the conflict list; staff move or cancel those appointments
(the patient is told) and retry. Nothing is ever cancelled by the change itself.

What staff see of an appointment is deliberately small: ids, doctor, service, times, status and
how it was created. No patient name, phone or chat text is read here at all.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from app.audit import write_audit
from app.auth.staff_sessions import StaffSession
from app.availability import _label as full_date_label
from app.bookings import REMINDER_LEAD, _find_open_slot, _lock_account
from app.changes import _drop_reminders
from app.consent import consents_to_sms
from app.notifications.sms import SmsProvider
from app.notifications.templates import render
from app.timeutil import to_branch_time
from app.waitlist import FreedTime, offer_freed_time

log = logging.getLogger(__name__)


class NotFound(Exception):
    """No such doctor, appointment or patient profile in this staff member's branch."""


class SlotUnavailable(Exception):
    """The time is taken, outside working hours, or no longer offered."""


class WrongState(Exception):
    def __init__(self, code: str, message: str):
        self.code, self.message = code, message


class Conflicts(Exception):
    """Confirmed appointments the change would strand. ``conflicts`` is the list to show."""

    code = "appointment_conflicts"
    message = (
        "Confirmed appointments are affected. Move or cancel them first; the patients will be told."
    )

    def __init__(self, conflicts: list[dict]):
        self.conflicts = conflicts


@dataclass(frozen=True)
class Done:
    """What a change did. ``patient_notified`` is False without SMS consent or on a failure."""

    appointment_id: int
    status: str
    start_at: datetime
    label: str
    patient_notified: bool = False


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


# ---- reading ----


def _branch_tz(conn: Connection, branch_id: int) -> ZoneInfo:
    return ZoneInfo(
        conn.execute(
            text("SELECT timezone FROM branches WHERE id = :b"), {"b": branch_id}
        ).scalar_one()
    )


def _appointment_out(row: Any) -> dict:
    return {
        "appointment_id": row.id,
        "doctor_id": row.doctor_id,
        "doctor_name": row.doctor_name,
        "service_id": row.service_id,
        "service_name": row.service_name,
        "start_at": _iso(row.start_at),
        "end_at": _iso(row.end_at),
        "label": full_date_label(to_branch_time(row.start_at, row.timezone)),
        "status": row.status,
        "created_via": row.created_via,
    }


_APPOINTMENT = (
    "SELECT a.id, a.doctor_id, d.display_name AS doctor_name, a.service_id, "
    "s.name AS service_name, a.start_at, a.end_at, a.status, a.created_via, a.account_id, "
    "b.timezone FROM appointments a JOIN doctors d ON d.id = a.doctor_id "
    "JOIN services s ON s.id = a.service_id JOIN branches b ON b.id = a.branch_id "
)


# The fixed fields of a listed appointment, apart from its ``date``. None identifies a patient.
_LISTED = (
    "appointment_id",
    "doctor_id",
    "doctor_name",
    "service_id",
    "service_name",
    "start_at",
    "end_at",
    "label",
    "status",
)


def get_appointment(engine: Engine, staff: StaffSession, appointment_id: int) -> dict:
    with engine.connect() as conn:
        row = conn.execute(
            text(_APPOINTMENT + "WHERE a.id = :i AND a.branch_id = :b"),
            {"i": appointment_id, "b": staff.branch_id},
        ).one_or_none()
    if row is None:
        raise NotFound
    return _appointment_out(row)


def calendar(
    engine: Engine,
    staff: StaffSession,
    date_from: date,
    date_to: date,
    doctor_id: int | None,
    status: str | None = None,
) -> list[dict]:
    """The branch's appointments for the branch-local days ``date_from`` to ``date_to``."""
    with engine.connect() as conn:
        tz = _branch_tz(conn, staff.branch_id)
        start = datetime.combine(date_from, time.min, tzinfo=tz)
        end = datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=tz)
        rows = conn.execute(
            text(
                _APPOINTMENT + "WHERE a.branch_id = :b AND a.start_at >= :s AND a.start_at < :e "
                "AND (CAST(:d AS bigint) IS NULL OR a.doctor_id = :d) "
                "AND (CAST(:st AS text) IS NULL OR a.status = :st) ORDER BY a.start_at, a.id"
            ),
            {"b": staff.branch_id, "s": start, "e": end, "d": doctor_id, "st": status},
        ).all()
    return [_appointment_out(row) for row in rows]


def branch_week(
    engine: Engine, staff: StaffSession, now: datetime, date_from: date | None, date_to: date | None
) -> tuple[date, date]:
    """The asked range. A missing end makes it one week; with neither, it starts today here."""
    week = timedelta(days=6)
    if date_from is None and date_to is None:
        with engine.connect() as conn:
            date_from = now.astimezone(_branch_tz(conn, staff.branch_id)).date()
    if date_from is None:
        return date_to - week, date_to
    return date_from, date_to or date_from + week


def list_appointments(
    engine: Engine,
    staff: StaffSession,
    date_from: date,
    date_to: date,
    doctor_id: int | None,
    status: str | None,
) -> list[dict]:
    """The calendar's rows for the unified app, each with the branch-local day it starts on."""
    rows = calendar(engine, staff, date_from, date_to, doctor_id, status)
    with engine.connect() as conn:
        tz = _branch_tz(conn, staff.branch_id)
    return [
        {key: row[key] for key in _LISTED}
        | {"date": datetime.fromisoformat(row["start_at"]).astimezone(tz).date().isoformat()}
        for row in rows
    ]


def list_doctors(engine: Engine, staff: StaffSession) -> list[dict]:
    with engine.connect() as conn:
        doctors = conn.execute(
            text(
                "SELECT d.id, d.display_name, d.active, d.shift_id, sh.name AS shift_name "
                "FROM doctors d JOIN shifts sh ON sh.id = d.shift_id "
                "WHERE d.branch_id = :b ORDER BY d.id"
            ),
            {"b": staff.branch_id},
        ).all()
        hours = conn.execute(
            text(
                "SELECT w.doctor_id, w.weekday, w.start_time, w.end_time FROM working_hours w "
                "JOIN doctors d ON d.id = w.doctor_id WHERE d.branch_id = :b "
                "ORDER BY w.doctor_id, w.weekday"
            ),
            {"b": staff.branch_id},
        ).all()
    return [
        {
            "id": d.id,
            "display_name": d.display_name,
            "active": d.active,
            "shift_id": d.shift_id,
            "shift_name": d.shift_name,
            "working_hours": [
                {
                    "weekday": h.weekday,
                    "start_time": h.start_time.strftime("%H:%M"),
                    "end_time": h.end_time.strftime("%H:%M"),
                }
                for h in hours
                if h.doctor_id == d.id
            ],
        }
        for d in doctors
    ]


def _doctor(conn: Connection, staff: StaffSession, doctor_id: int, *, lock: bool = False) -> Any:
    row = conn.execute(
        text(
            "SELECT id, display_name, branch_id, shift_id FROM doctors "
            "WHERE id = :d AND branch_id = :b" + (" FOR NO KEY UPDATE" if lock else "")
        ),
        {"d": doctor_id, "b": staff.branch_id},
    ).one_or_none()
    if row is None:
        raise NotFound
    return row


def list_time_off(engine: Engine, staff: StaffSession, doctor_id: int, now: datetime) -> list[dict]:
    with engine.connect() as conn:
        _doctor(conn, staff, doctor_id)
        rows = conn.execute(
            text(
                "SELECT id, start_at, end_at, reason FROM time_off "
                "WHERE doctor_id = :d AND end_at > :now ORDER BY start_at"
            ),
            {"d": doctor_id, "now": now},
        ).all()
    return [
        {"id": r.id, "start_at": _iso(r.start_at), "end_at": _iso(r.end_at), "reason": r.reason}
        for r in rows
    ]


# ---- D9: conflicts ----


def _conflict_list(rows: list[Any]) -> list[dict]:
    return [_appointment_out(row) for row in rows]


def _confirmed_in(conn: Connection, doctor_id: int, start: datetime, end: datetime) -> list[dict]:
    rows = conn.execute(
        text(
            _APPOINTMENT + "WHERE a.doctor_id = :d AND a.status = 'confirmed' "
            "AND a.start_at < :e AND a.end_at > :s ORDER BY a.start_at, a.id"
        ),
        {"d": doctor_id, "s": start, "e": end},
    ).all()
    return _conflict_list(rows)


def _covered(
    pattern: dict[int, tuple[time, time]], tz: ZoneInfo, start: datetime, end: datetime
) -> bool:
    """Does one shift of the weekly pattern contain the whole appointment? An end time at or
    before the start time means the shift runs past midnight into the next day."""
    local = start.astimezone(tz).date()
    for day in (local, local - timedelta(days=1)):
        if day.weekday() not in pattern:
            continue
        shift_start, shift_end = pattern[day.weekday()]
        opens = datetime.combine(day, shift_start, tzinfo=tz)
        end_day = day + timedelta(days=1) if shift_end <= shift_start else day
        closes = datetime.combine(end_day, shift_end, tzinfo=tz)
        if opens <= start and end <= closes:
            return True
    return False


def _stranded(
    conn: Connection,
    branch_id: int,
    doctor_id: int,
    pattern: dict[int, tuple[time, time]],
    now: datetime,
) -> list[dict]:
    tz = _branch_tz(conn, branch_id)
    rows = conn.execute(
        text(
            _APPOINTMENT + "WHERE a.doctor_id = :d AND a.status = 'confirmed' "
            "AND a.start_at >= :now ORDER BY a.start_at, a.id"
        ),
        {"d": doctor_id, "now": now},
    ).all()
    return _conflict_list([r for r in rows if not _covered(pattern, tz, r.start_at, r.end_at)])


def _lapse_holds(conn: Connection, doctor_id: int, start: datetime, end: datetime) -> None:
    """A live hold inside a window staff just closed must not be confirmable."""
    conn.execute(
        text(
            "UPDATE pending_actions SET status = 'expired' WHERE doctor_id = :d "
            "AND status = 'pending' AND type IN ('booking', 'reschedule') "
            "AND start_at < :e AND end_at > :s"
        ),
        {"d": doctor_id, "s": start, "e": end},
    )


# ---- time off, working hours, shifts ----


def add_time_off(
    engine: Engine,
    staff: StaffSession,
    doctor_id: int,
    start_at: datetime,
    end_at: datetime,
    reason: str | None,
    now: datetime,
) -> int:
    with engine.begin() as conn:
        _doctor(conn, staff, doctor_id, lock=True)
        conflicts = _confirmed_in(conn, doctor_id, start_at, end_at)
        if conflicts:
            raise Conflicts(conflicts)
        time_off_id = conn.execute(
            text(
                "INSERT INTO time_off (doctor_id, start_at, end_at, reason) "
                "VALUES (:d, :s, :e, :r) RETURNING id"
            ),
            {"d": doctor_id, "s": start_at, "e": end_at, "r": reason},
        ).scalar_one()
        _lapse_holds(conn, doctor_id, start_at, end_at)
        write_audit(
            conn,
            actor=f"user:{staff.user_id}",
            action="time_off.created",
            entity="time_off",
            entity_id=time_off_id,
            at=now,
            after={
                "doctor_id": doctor_id,
                "branch_id": staff.branch_id,
                "start_at": _iso(start_at),
                "end_at": _iso(end_at),
            },
        )
    return time_off_id


def remove_time_off(
    engine: Engine, staff: StaffSession, doctor_id: int, time_off_id: int, now: datetime
) -> None:
    """Removing time off only opens times, so there is nothing to refuse."""
    with engine.begin() as conn:
        _doctor(conn, staff, doctor_id, lock=True)
        gone = conn.execute(
            text(
                "DELETE FROM time_off WHERE id = :i AND doctor_id = :d RETURNING start_at, end_at"
            ),
            {"i": time_off_id, "d": doctor_id},
        ).one_or_none()
        if gone is None:
            raise NotFound
        write_audit(
            conn,
            actor=f"user:{staff.user_id}",
            action="time_off.removed",
            entity="time_off",
            entity_id=time_off_id,
            at=now,
            before={
                "doctor_id": doctor_id,
                "start_at": _iso(gone.start_at),
                "end_at": _iso(gone.end_at),
            },
        )


def _replace_pattern(
    conn: Connection,
    branch_id: int,
    doctor_id: int,
    pattern: dict[int, tuple[time, time]],
    now: datetime,
) -> None:
    stranded = _stranded(conn, branch_id, doctor_id, pattern, now)
    if stranded:
        raise Conflicts(stranded)
    conn.execute(text("DELETE FROM working_hours WHERE doctor_id = :d"), {"d": doctor_id})
    for weekday, (start, end) in sorted(pattern.items()):
        conn.execute(
            text(
                "INSERT INTO working_hours (doctor_id, weekday, start_time, end_time) "
                "VALUES (:d, :w, :s, :e)"
            ),
            {"d": doctor_id, "w": weekday, "s": start, "e": end},
        )
    tz = _branch_tz(conn, branch_id)
    holds = conn.execute(
        text(
            "SELECT id, start_at, end_at FROM pending_actions WHERE doctor_id = :d "
            "AND status = 'pending' AND type IN ('booking', 'reschedule') "
            "AND start_at IS NOT NULL AND end_at > :now"
        ),
        {"d": doctor_id, "now": now},
    ).all()
    for hold in holds:
        if not _covered(pattern, tz, hold.start_at, hold.end_at):
            conn.execute(
                text("UPDATE pending_actions SET status = 'expired' WHERE id = :i"),
                {"i": hold.id},
            )


def _pattern(conn: Connection, doctor_id: int) -> dict[int, tuple[time, time]]:
    rows = conn.execute(
        text("SELECT weekday, start_time, end_time FROM working_hours WHERE doctor_id = :d"),
        {"d": doctor_id},
    ).all()
    return {r.weekday: (r.start_time, r.end_time) for r in rows}


def _describe(pattern: dict[int, tuple[time, time]]) -> dict:
    return {str(d): f"{s:%H:%M}-{e:%H:%M}" for d, (s, e) in sorted(pattern.items())}


def set_working_hours(
    engine: Engine,
    staff: StaffSession,
    doctor_id: int,
    pattern: dict[int, tuple[time, time]],
    now: datetime,
) -> None:
    with engine.begin() as conn:
        _doctor(conn, staff, doctor_id, lock=True)
        before = _pattern(conn, doctor_id)
        _replace_pattern(conn, staff.branch_id, doctor_id, pattern, now)
        write_audit(
            conn,
            actor=f"user:{staff.user_id}",
            action="working_hours.changed",
            entity="doctor",
            entity_id=doctor_id,
            at=now,
            before=_describe(before),
            after=_describe(pattern),
        )


def shift_times(conn: Connection, shift_id: int) -> tuple[time, time]:
    """A shift's start and end. Raises ``NotFound`` for an unknown shift."""
    shift = conn.execute(
        text("SELECT start_time, end_time FROM shifts WHERE id = :s"), {"s": shift_id}
    ).one_or_none()
    if shift is None:
        raise NotFound
    return shift.start_time, shift.end_time


def put_on_shift(
    conn: Connection,
    branch_id: int,
    doctor_id: int,
    shift_id: int,
    times: tuple[time, time],
    weekdays: list[int],
    now: datetime,
) -> None:
    """Working hours from a shift (``times``, from ``shift_times``) on ``weekdays``, and the
    doctor's ``shift_id``, inside the caller's transaction with the doctor locked. Raises
    ``Conflicts`` while confirmed appointments would be stranded (D9). The caller audits."""
    pattern = {w: times for w in weekdays}
    _replace_pattern(conn, branch_id, doctor_id, pattern, now)
    conn.execute(
        text("UPDATE doctors SET shift_id = :s WHERE id = :d"), {"s": shift_id, "d": doctor_id}
    )


def move_to_shift(
    conn: Connection, branch_id: int, doctor_id: int, shift_id: int, now: datetime
) -> None:
    """The D9 shift change, inside the caller's transaction with the doctor locked: the new
    shift's times on the weekdays the doctor works now (every day if none). Raises ``NotFound``
    for an unknown shift and ``Conflicts`` while confirmed appointments would be stranded; the
    caller writes the audit entry. Shared by the staff and admin routes."""
    times = shift_times(conn, shift_id)
    weekdays = sorted(_pattern(conn, doctor_id)) or list(range(7))
    put_on_shift(conn, branch_id, doctor_id, shift_id, times, weekdays, now)


def change_shift(
    engine: Engine, staff: StaffSession, doctor_id: int, shift_id: int, now: datetime
) -> None:
    """Move a doctor to another shift, on the weekdays they work now (every day if none)."""
    with engine.begin() as conn:
        doctor = _doctor(conn, staff, doctor_id, lock=True)
        move_to_shift(conn, staff.branch_id, doctor_id, shift_id, now)
        write_audit(
            conn,
            actor=f"user:{staff.user_id}",
            action="doctor.shift_changed",
            entity="doctor",
            entity_id=doctor_id,
            at=now,
            before={"shift_id": doctor.shift_id},
            after={"shift_id": shift_id},
        )


# ---- appointments ----


def _lock_appointment(conn: Connection, staff: StaffSession, appointment_id: int) -> Any:
    """Lock the account, then the appointment: the order the patient-side changes use."""
    row = conn.execute(
        text("SELECT account_id FROM appointments WHERE id = :i AND branch_id = :b"),
        {"i": appointment_id, "b": staff.branch_id},
    ).one_or_none()
    if row is None:
        raise NotFound
    _lock_account(conn, row.account_id)
    appointment = conn.execute(
        text(_APPOINTMENT + "WHERE a.id = :i AND a.branch_id = :b FOR UPDATE OF a"),
        {"i": appointment_id, "b": staff.branch_id},
    ).one_or_none()
    if appointment is None:
        raise NotFound
    return appointment


def _reminder(
    conn: Connection, account_id: int, appointment_id: int, start_at: datetime, now: datetime
) -> None:
    due = start_at - REMINDER_LEAD
    if due > now:
        conn.execute(
            text(
                "INSERT INTO notifications (account_id, type, channel, status, appointment_id, "
                "due_at) VALUES (:a, 'reminder_24h', 'sms', 'scheduled', :ap, :due)"
            ),
            {"a": account_id, "ap": appointment_id, "due": due},
        )


def _notify(
    engine: Engine,
    sms: SmsProvider,
    account_id: int,
    appointment_id: int,
    kind: str,
    body: str,
    now: datetime,
) -> bool:
    """Tell the patient, only with SMS consent, after the change has committed. The notice is
    recorded either way. The text names the doctor and the time, never a patient."""
    with engine.begin() as conn:
        account = conn.execute(
            text(
                "SELECT phone, notification_channel, consent_flags "
                "FROM patient_accounts WHERE id = :a"
            ),
            {"a": account_id},
        ).one()
        status = "skipped"
        if account.phone is not None and consents_to_sms(
            account.notification_channel, account.consent_flags
        ):
            try:
                sms.send(account.phone, body)
                status = "sent"
            except Exception:  # an outage must not undo a committed change
                log.warning("sms provider failed to send a staff notice")
                status = "failed"
        conn.execute(
            text(
                "INSERT INTO notifications (account_id, type, channel, status, appointment_id, "
                "sent_at) VALUES (:a, :t, 'sms', :s, :ap, :at)"
            ),
            {
                "a": account_id,
                "t": kind,
                "s": status,
                "ap": appointment_id,
                "at": now if status == "sent" else None,
            },
        )
    return status == "sent"


def cancel_appointment(
    engine: Engine, sms: SmsProvider, staff: StaffSession, appointment_id: int, now: datetime
) -> Done:
    with engine.begin() as conn:
        appointment = _lock_appointment(conn, staff, appointment_id)
        if appointment.status != "confirmed":
            raise WrongState("not_confirmed", "Only a confirmed appointment can be cancelled.")
        conn.execute(
            text("UPDATE appointments SET status = 'cancelled' WHERE id = :i"),
            {"i": appointment_id},
        )
        _drop_reminders(conn, appointment_id)
        conn.execute(  # a staged change on it is void
            text(
                "UPDATE pending_actions SET status = 'expired' "
                "WHERE appointment_id = :i AND status = 'pending'"
            ),
            {"i": appointment_id},
        )
        write_audit(
            conn,
            actor=f"user:{staff.user_id}",
            action="appointment.cancelled_by_staff",
            entity="appointment",
            entity_id=appointment_id,
            at=now,
            before={"status": "confirmed", "start_at": _iso(appointment.start_at)},
            after={"status": "cancelled", "branch_id": staff.branch_id},
        )
    label = full_date_label(to_branch_time(appointment.start_at, appointment.timezone))
    notified = _notify(
        engine,
        sms,
        appointment.account_id,
        appointment_id,
        "staff_cancelled",
        render("staff_cancelled", doctor=appointment.doctor_name, when=label),
        now,
    )
    offer_freed_time(
        engine,
        sms,
        FreedTime(
            branch_id=staff.branch_id,
            doctor_id=appointment.doctor_id,
            service_id=appointment.service_id,
            start_at=appointment.start_at,
            end_at=appointment.end_at,
            except_account_id=appointment.account_id,
        ),
        now,
    )
    return Done(appointment_id, "cancelled", appointment.start_at, label, notified)


def move_appointment(
    engine: Engine,
    sms: SmsProvider,
    staff: StaffSession,
    *,
    secret: str,
    appointment_id: int,
    doctor_id: int,
    start_at: datetime,
    now: datetime,
) -> Done:
    with engine.begin() as conn:
        appointment = _lock_appointment(conn, staff, appointment_id)
        _doctor(conn, staff, doctor_id, lock=True)
        if appointment.status != "confirmed":
            raise WrongState("not_confirmed", "Only a confirmed appointment can be moved.")
        # A time cannot clash with itself: the engine looks past the appointment being moved.
        slot = _find_open_slot(
            conn,
            secret=secret,
            now=now,
            branch_id=staff.branch_id,
            doctor_id=doctor_id,
            service_id=appointment.service_id,
            start_at=start_at,
            exclude_appointment_id=appointment_id,
        )
        if slot is None:
            raise SlotUnavailable
        try:
            with conn.begin_nested():
                conn.execute(
                    text(
                        "UPDATE appointments SET doctor_id = :d, start_at = :s, end_at = :e, "
                        "reschedule_count = reschedule_count + 1 WHERE id = :i"
                    ),
                    {"d": doctor_id, "s": slot.start_at, "e": slot.end_at, "i": appointment_id},
                )
        except IntegrityError:
            raise SlotUnavailable from None
        _drop_reminders(conn, appointment_id)
        _reminder(conn, appointment.account_id, appointment_id, slot.start_at, now)
        conn.execute(  # a staged change on it is void
            text(
                "UPDATE pending_actions SET status = 'expired' "
                "WHERE appointment_id = :i AND status = 'pending'"
            ),
            {"i": appointment_id},
        )
        write_audit(
            conn,
            actor=f"user:{staff.user_id}",
            action="appointment.moved_by_staff",
            entity="appointment",
            entity_id=appointment_id,
            at=now,
            before={"doctor_id": appointment.doctor_id, "start_at": _iso(appointment.start_at)},
            after={
                "doctor_id": doctor_id,
                "start_at": _iso(slot.start_at),
                "branch_id": staff.branch_id,
            },
        )
        new_doctor = conn.execute(
            text("SELECT display_name FROM doctors WHERE id = :d"), {"d": doctor_id}
        ).scalar_one()
    label = full_date_label(to_branch_time(slot.start_at, appointment.timezone))
    notified = _notify(
        engine,
        sms,
        appointment.account_id,
        appointment_id,
        "staff_moved",
        render("staff_moved", doctor=new_doctor, when=label),
        now,
    )
    still_taken = (
        doctor_id == appointment.doctor_id
        and slot.start_at < appointment.end_at
        and appointment.start_at < slot.end_at
    )
    if not still_taken:  # the old time is open again
        offer_freed_time(
            engine,
            sms,
            FreedTime(
                branch_id=staff.branch_id,
                doctor_id=appointment.doctor_id,
                service_id=appointment.service_id,
                start_at=appointment.start_at,
                end_at=appointment.end_at,
                except_account_id=appointment.account_id,
            ),
            now,
        )
    return Done(appointment_id, "confirmed", slot.start_at, label, notified)


def mark_no_show(engine: Engine, staff: StaffSession, appointment_id: int, now: datetime) -> Done:
    return _record_outcome(engine, staff, appointment_id, now, "no_show", "a no-show")


def mark_completed(engine: Engine, staff: StaffSession, appointment_id: int, now: datetime) -> Done:
    return _record_outcome(engine, staff, appointment_id, now, "completed", "completed")


def _record_outcome(
    engine: Engine,
    staff: StaffSession,
    appointment_id: int,
    now: datetime,
    status: str,
    words: str,
) -> Done:
    """How a visit that has begun ended. Only a confirmed one, so a second press changes nothing."""
    with engine.begin() as conn:
        appointment = _lock_appointment(conn, staff, appointment_id)
        if appointment.status != "confirmed":
            raise WrongState("not_confirmed", f"Only a confirmed appointment can be {words}.")
        if appointment.start_at > now:
            raise WrongState("not_started", "That appointment has not started yet.")
        conn.execute(
            text("UPDATE appointments SET status = :s WHERE id = :i"),
            {"s": status, "i": appointment_id},
        )
        _drop_reminders(conn, appointment_id)
        write_audit(
            conn,
            actor=f"user:{staff.user_id}",
            action=f"appointment.{status}",
            entity="appointment",
            entity_id=appointment_id,
            at=now,
            before={"status": "confirmed"},
            after={"status": status, "branch_id": staff.branch_id},
        )
    label = full_date_label(to_branch_time(appointment.start_at, appointment.timezone))
    return Done(appointment_id, status, appointment.start_at, label)


def book_for_patient(
    engine: Engine,
    staff: StaffSession,
    *,
    secret: str,
    account_id: int,
    profile_id: int,
    doctor_id: int,
    service_id: int,
    start_at: datetime,
    now: datetime,
) -> Done:
    """A booking made at the desk. The patient is present, so there is no hold and no Confirm
    step; the same availability engine and the exclusion constraint still decide the time.

    The patient must be one this branch deals with: a walk-in it created, or an account that
    already has an appointment here.
    """
    with engine.begin() as conn:
        _lock_account(conn, account_id)
        known = conn.execute(
            text(
                "SELECT 1 FROM patient_profiles p WHERE p.id = :p AND p.account_id = :a "
                "AND (p.preferred_branch_id = :b OR EXISTS (SELECT 1 FROM appointments x "
                "WHERE x.account_id = :a AND x.branch_id = :b))"
            ),
            {"p": profile_id, "a": account_id, "b": staff.branch_id},
        ).first()
        if known is None:
            raise NotFound
        doctor = _doctor(conn, staff, doctor_id, lock=True)
        slot = _find_open_slot(
            conn,
            secret=secret,
            now=now,
            branch_id=staff.branch_id,
            doctor_id=doctor_id,
            service_id=service_id,
            start_at=start_at,
        )
        if slot is None:
            raise SlotUnavailable
        try:
            with conn.begin_nested():
                appointment_id = conn.execute(
                    text(
                        "INSERT INTO appointments (account_id, profile_id, branch_id, doctor_id, "
                        "service_id, start_at, end_at, status, created_via) VALUES "
                        "(:a, :p, :b, :d, :s, :st, :en, 'confirmed', 'portal') RETURNING id"
                    ),
                    {
                        "a": account_id,
                        "p": profile_id,
                        "b": staff.branch_id,
                        "d": doctor_id,
                        "s": service_id,
                        "st": slot.start_at,
                        "en": slot.end_at,
                    },
                ).scalar_one()
        except IntegrityError:
            raise SlotUnavailable from None
        _reminder(conn, account_id, appointment_id, slot.start_at, now)
        write_audit(
            conn,
            actor=f"user:{staff.user_id}",
            action="booking.created_by_staff",
            entity="appointment",
            entity_id=appointment_id,
            at=now,
            after={
                "profile_id": profile_id,
                "doctor_id": doctor.id,
                "service_id": service_id,
                "branch_id": staff.branch_id,
                "start_at": _iso(slot.start_at),
                "created_via": "portal",
            },
        )
        tz_name = conn.execute(
            text("SELECT timezone FROM branches WHERE id = :b"), {"b": staff.branch_id}
        ).scalar_one()
    label = full_date_label(to_branch_time(slot.start_at, tz_name))
    return Done(appointment_id, "confirmed", slot.start_at, label)


# ---- aggregate report (STF-07): counts and rates, never a patient ----


def appointment_report(engine: Engine) -> dict:
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT b.id AS branch_id, "
                "count(a.id) FILTER (WHERE a.status = 'confirmed') AS confirmed, "
                "count(a.id) FILTER (WHERE a.status = 'completed') AS completed, "
                "count(a.id) FILTER (WHERE a.status = 'cancelled') AS cancelled, "
                "count(a.id) FILTER (WHERE a.status = 'no_show') AS no_show "
                "FROM branches b LEFT JOIN appointments a ON a.branch_id = b.id "
                "GROUP BY b.id ORDER BY b.id"
            )
        ).all()

    def line(
        branch_id: int | None, confirmed: int, completed: int, cancelled: int, no_show: int
    ) -> dict:
        total = confirmed + completed + cancelled + no_show
        kept = total - cancelled  # the visits that were still on the books
        return {
            "branch_id": branch_id,
            "total": total,
            "confirmed": confirmed,
            "completed": completed,
            "cancelled": cancelled,
            "no_show": no_show,
            "cancellation_rate": round(cancelled / total, 4) if total else 0.0,
            "no_show_rate": round(no_show / kept, 4) if kept else 0.0,
        }

    branches = [line(r.branch_id, r.confirmed, r.completed, r.cancelled, r.no_show) for r in rows]
    overall = line(
        None,
        sum(r.confirmed for r in rows),
        sum(r.completed for r in rows),
        sum(r.cancelled for r in rows),
        sum(r.no_show for r in rows),
    )
    return {"branches": branches, "overall": overall}
