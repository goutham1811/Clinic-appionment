"""SMS confirmation and the 24-hour reminder (plan sections 9.2, 9.9, 12).

The reminder is a ``notifications`` row in PostgreSQL (written when the booking is confirmed), so
a worker or Redis restart loses nothing; ``send_due_reminders`` is run by a Celery beat task. It
is safe to run on several workers at once: each row is handled under the account lock, taken
before the row, like every account-level write. Consent is checked when the message is sent, so
a withdrawal stops reminders at once. Message text carries only doctor, date and time.
"""

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Engine, text

from app.availability import _label as full_date_label
from app.consent import consents_to_sms
from app.notifications.sms import SmsProvider
from app.notifications.templates import render
from app.timeutil import to_branch_time

log = logging.getLogger(__name__)

BATCH = 200

_DETAILS = (
    "SELECT a.status AS appointment_status, a.start_at, d.display_name AS doctor_name, "
    "b.timezone, pa.phone, pa.notification_channel, pa.consent_flags "
    "FROM appointments a JOIN doctors d ON d.id = a.doctor_id "
    "JOIN branches b ON b.id = d.branch_id, patient_accounts pa "
)


def _when(row: Any) -> str:
    return full_date_label(to_branch_time(row.start_at, row.timezone))


def _has_phone(row: Any) -> bool:
    return bool(row.phone and row.phone.strip())


def _try_send(sms: SmsProvider, phone: str, body: str) -> bool:
    try:
        sms.send(phone, body)
    except Exception:  # a provider outage must not stop the job; the row stays to retry
        log.warning("sms provider failed to send a notification")
        return False
    return True


def send_confirmation(engine: Engine, sms: SmsProvider, appointment_id: int, now: datetime) -> bool:
    """The confirmation SMS after a booking, only with consent. Records what was sent."""
    with engine.begin() as conn:
        row = conn.execute(
            text(_DETAILS + "WHERE a.id = :ap AND pa.id = a.account_id"), {"ap": appointment_id}
        ).one_or_none()
        if row is None or not consents_to_sms(row.notification_channel, row.consent_flags):
            return False
        if not _has_phone(row):  # a walk-in profile may have no number: nothing to send to
            return False
        body = render("booking_confirmation", doctor=row.doctor_name, when=_when(row))
        account_id = conn.execute(
            text("SELECT account_id FROM appointments WHERE id = :ap"), {"ap": appointment_id}
        ).scalar_one()
    sent = _try_send(sms, row.phone, body)
    with engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO notifications (account_id, type, channel, status, appointment_id, "
                "sent_at) VALUES (:a, 'booking_confirmation', 'sms', :s, :ap, :at)"
            ),
            {
                "a": account_id,
                "s": "sent" if sent else "failed",
                "ap": appointment_id,
                "at": now if sent else None,
            },
        )
    return sent


def _close(conn: Connection, notification_id: int, status: str, now: datetime | None) -> None:
    conn.execute(
        text("UPDATE notifications SET status = :s, sent_at = :at WHERE id = :id"),
        {"s": status, "at": now, "id": notification_id},
    )


def _send_one(engine: Engine, sms: SmsProvider, notification_id: int, account_id: int, now) -> bool:
    with engine.begin() as conn:
        # Account first, then the notification row: the same order as cancel and consent.
        conn.execute(
            text("SELECT id FROM patient_accounts WHERE id = :a FOR UPDATE"), {"a": account_id}
        )
        note = conn.execute(
            text(
                "SELECT appointment_id FROM notifications "
                "WHERE id = :id AND status = 'scheduled' FOR UPDATE"
            ),
            {"id": notification_id},
        ).one_or_none()
        if note is None:  # another worker sent it, or it was cancelled
            return False
        row = conn.execute(
            text(_DETAILS + "WHERE a.id = :ap AND pa.id = :acct"),
            {"ap": note.appointment_id, "acct": account_id},
        ).one()
        if row.appointment_status != "confirmed":
            _close(conn, notification_id, "cancelled", None)
            return False
        if row.start_at <= now:  # the job was down past the visit: too late to remind
            _close(conn, notification_id, "skipped", None)
            return False
        if not consents_to_sms(row.notification_channel, row.consent_flags):
            _close(conn, notification_id, "skipped", None)
            return False
        if not _has_phone(row):  # no number will appear by retrying
            _close(conn, notification_id, "skipped", None)
            return False
        body = render("reminder_24h", doctor=row.doctor_name, when=_when(row))
        if not _try_send(sms, row.phone, body):
            return False  # stays scheduled; the next run retries
        _close(conn, notification_id, "sent", now)
        return True


def send_due_reminders(engine: Engine, sms: SmsProvider, now: datetime) -> int:
    """Send every reminder that has come due. Returns how many went out."""
    with engine.connect() as conn:
        due = conn.execute(
            text(
                "SELECT id, account_id FROM notifications WHERE status = 'scheduled' "
                "AND type = 'reminder_24h' AND due_at <= :now ORDER BY due_at LIMIT :n"
            ),
            {"now": now, "n": BATCH},
        ).all()
    return sum(_send_one(engine, sms, row.id, row.account_id, now) for row in due)
