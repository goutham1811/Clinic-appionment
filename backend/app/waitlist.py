"""The waitlist (plan sections 8.3 and 14 Phase 5; WL-01 to WL-03).

A verified patient asks to be told when a time opens for a service, at one branch, within a
window they choose. When an appointment is cancelled or moved, the freed time is offered to the
first patient waiting for it, by SMS and only with consent. An offer books nothing: the patient
books the time through the normal chat flow, so the hold, the Confirm button and the
double-booking guarantee are unchanged.

Joining writes only to this account (the identity is the server session's). Offering sends after
the cancel has committed, so a provider outage never undoes a cancel; an entry whose message
could not be sent stays ``waiting`` and is tried again on the next freed time.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, text

from app.audit import write_audit
from app.availability import _label as full_date_label
from app.bookings import _lock_account
from app.consent import consents_to_sms
from app.notifications.sms import SmsProvider
from app.profiles import GuardianConsentRequired, get_profile
from app.reminders import _try_send
from app.timeutil import to_branch_time

__all__ = [
    "FreedTime",
    "InvalidWindow",
    "ServiceNotFound",
    "WaitlistEntry",
    "join_waitlist",
    "offer_freed_time",
]


class InvalidWindow(Exception):
    """The window is empty, in the past, or too short for the service."""


class ServiceNotFound(Exception):
    """No such service, branch, or doctor for that service at that branch."""


@dataclass(frozen=True)
class FreedTime:
    """A time that has just opened up. ``except_account_id`` is the patient who freed it."""

    branch_id: int
    doctor_id: int
    service_id: int
    start_at: datetime
    end_at: datetime
    except_account_id: int | None = None


@dataclass(frozen=True)
class WaitlistEntry:
    id: int
    profile_id: int
    profile_label: str
    branch_id: int
    service_id: int
    doctor_id: int | None
    window_start: datetime
    window_end: datetime
    status: str


def join_waitlist(
    engine: Engine,
    *,
    account_id: int,
    profile_id: int,
    branch_id: int,
    service_id: int,
    doctor_id: int | None,
    window_start: datetime,
    window_end: datetime,
    now: datetime,
) -> WaitlistEntry:
    """Add one of the account's profiles to the waitlist. Joining the same window again returns
    the entry that is already there.

    Raises ``ProfileNotFound``, ``GuardianConsentRequired``, ``ServiceNotFound`` or
    ``InvalidWindow``.
    """
    if window_end <= window_start or window_end <= now:
        raise InvalidWindow
    with engine.begin() as conn:
        _lock_account(conn, account_id)
        profile = get_profile(conn, account_id, profile_id, now)
        if profile.is_minor and profile.guardian_consent_at is None:
            raise GuardianConsentRequired
        service = conn.execute(
            text(
                "SELECT s.duration_min FROM services s JOIN branches b ON b.id = :b WHERE s.id = :s"
            ),
            {"b": branch_id, "s": service_id},
        ).one_or_none()
        if service is None:
            raise ServiceNotFound
        if doctor_id is not None:
            offers = conn.execute(
                text(
                    "SELECT 1 FROM doctors d JOIN doctor_services ds ON ds.doctor_id = d.id "
                    "WHERE d.id = :d AND d.branch_id = :b AND ds.service_id = :s"
                ),
                {"d": doctor_id, "b": branch_id, "s": service_id},
            ).scalar_one_or_none()
            if offers is None:
                raise ServiceNotFound
        if (window_end - window_start).total_seconds() < service.duration_min * 60:
            raise InvalidWindow
        row = conn.execute(
            text(
                "SELECT id, status FROM waitlist WHERE account_id = :a AND profile_id = :p "
                "AND branch_id = :b AND service_id = :s AND doctor_id IS NOT DISTINCT FROM :d "
                "AND window_start = :ws AND window_end = :we AND status = 'waiting'"
            ),
            {
                "a": account_id,
                "p": profile_id,
                "b": branch_id,
                "s": service_id,
                "d": doctor_id,
                "ws": window_start,
                "we": window_end,
            },
        ).one_or_none()
        if row is None:
            row_id = conn.execute(
                text(
                    "INSERT INTO waitlist (account_id, profile_id, branch_id, service_id, "
                    "doctor_id, window_start, window_end, status) "
                    "VALUES (:a, :p, :b, :s, :d, :ws, :we, 'waiting') RETURNING id"
                ),
                {
                    "a": account_id,
                    "p": profile_id,
                    "b": branch_id,
                    "s": service_id,
                    "d": doctor_id,
                    "ws": window_start,
                    "we": window_end,
                },
            ).scalar_one()
            write_audit(
                conn,
                actor=f"account:{account_id}",
                action="waitlist.joined",
                entity="waitlist",
                entity_id=row_id,
                at=now,
                after={"service_id": service_id, "branch_id": branch_id, "doctor_id": doctor_id},
            )
        else:
            row_id = row.id
    return WaitlistEntry(
        id=row_id,
        profile_id=profile_id,
        profile_label=profile.label,
        branch_id=branch_id,
        service_id=service_id,
        doctor_id=doctor_id,
        window_start=window_start,
        window_end=window_end,
        status="waiting",
    )


_MATCHING = (
    "SELECT w.id, w.account_id, pa.phone, pa.notification_channel, pa.consent_flags "
    "FROM waitlist w JOIN patient_accounts pa ON pa.id = w.account_id "
    "WHERE w.status = 'waiting' AND w.service_id = :s "
    "AND (w.branch_id IS NULL OR w.branch_id = :b) "
    "AND (w.doctor_id IS NULL OR w.doctor_id = :d) "
    "AND w.window_start <= :start AND w.window_end >= :end "
    "AND pa.deleted_at IS NULL AND (CAST(:ex AS bigint) IS NULL OR w.account_id <> :ex) "
    "ORDER BY w.id"
)


def offer_freed_time(engine: Engine, sms: SmsProvider, freed: FreedTime, now: datetime) -> bool:
    """Offer a freed time to the first waiting patient who matches and agreed to SMS.

    Call it after the change that freed the time has committed. Returns whether an offer went
    out. The message names the doctor and the full date, and nothing about the patient.
    """
    if freed.start_at <= now:
        return False
    with engine.connect() as conn:
        waiting = conn.execute(
            text(_MATCHING),
            {
                "s": freed.service_id,
                "b": freed.branch_id,
                "d": freed.doctor_id,
                "start": freed.start_at,
                "end": freed.end_at,
                "ex": freed.except_account_id,
            },
        ).all()
        place = conn.execute(
            text(
                "SELECT d.display_name, b.name AS branch_name, b.timezone FROM doctors d "
                "JOIN branches b ON b.id = d.branch_id WHERE d.id = :d"
            ),
            {"d": freed.doctor_id},
        ).one()
    when = full_date_label(to_branch_time(freed.start_at, place.timezone))
    body = (
        f"A time has opened with {place.display_name} at {place.branch_name} on {when}. "
        "Open the chat to book it before someone else does."
    )
    for entry in waiting:
        if not consents_to_sms(entry.notification_channel, entry.consent_flags):
            continue  # no consent, no message: it keeps waiting
        if not _claim(engine, entry):
            continue  # another cancellation took this patient first: try the next one
        if not _try_send(sms, entry.phone, body):
            _release(engine, entry.id)
            _record(engine, entry.account_id, "failed", None)
            continue
        _record(engine, entry.account_id, "sent", now)
        return True
    return False


def _claim(engine: Engine, entry: Any) -> bool:
    """Take a waiting entry for this offer before anything is sent, so two freed times at once
    cannot both text the same patient. Account lock first, as everywhere else."""
    with engine.begin() as conn:
        _lock_account(conn, entry.account_id)
        return (
            conn.execute(
                text(
                    "UPDATE waitlist SET status = 'offered' "
                    "WHERE id = :i AND status = 'waiting' RETURNING id"
                ),
                {"i": entry.id},
            ).one_or_none()
            is not None
        )


def _release(engine: Engine, entry_id: int) -> None:
    """The message could not be sent: the patient is still waiting."""
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE waitlist SET status = 'waiting' WHERE id = :i AND status = 'offered'"),
            {"i": entry_id},
        )


def _record(engine: Engine, account_id: int, status: str, sent_at: datetime | None) -> None:
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO notifications (account_id, type, channel, status, sent_at) "
                "VALUES (:a, 'waitlist_offer', 'sms', :s, :at)"
            ),
            {"a": account_id, "s": status, "at": sent_at},
        )
