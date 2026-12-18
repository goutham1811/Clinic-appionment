# ruff: noqa: F811  (the imported fixtures are used by name as test arguments)
"""SMS confirmations and durable reminders (plan sections 5, 9.2, 9.9, 12; Appendix A:
SMS-01 to SMS-06, PRV-11).

Same clinic and clock as ``test_bookings``: Monday 2026-03-02 09:00 IST. Phones are obvious fakes
and the fake SMS provider captures everything.
"""

from datetime import timedelta

from sqlalchemy import text

from app.db import make_engine
from app.notifications.sms import FakeSmsProvider, SentSms
from app.reminders import send_due_reminders
from tests.test_bookings import (  # noqa: F401  (fixtures)
    TOMORROW,
    alice,
    bob,
    clinic,
    ist,
    make_patient,
    rows,
)
from tests.test_reschedule_cancel import DAY_AFTER, book, cancel, confirm, reschedule


def consent(patient, given=True):
    if given:
        return patient.client.put("/account/consent/sms", headers=patient.headers)
    return patient.client.delete("/account/consent/sms", headers=patient.headers)


def phone_of(db, account_id):
    with db.connect() as conn:
        return conn.execute(
            text("SELECT phone FROM patient_accounts WHERE id = :a"), {"a": account_id}
        ).scalar_one()


def notifications(db):
    return rows(db, "SELECT * FROM notifications ORDER BY id")


def test_sms_01_confirming_with_consent_sends_the_confirmation(client, clinic, alice, sms):
    assert consent(alice).status_code == 200
    book(alice, clinic, 10)
    (message,) = sms.sent
    assert message.to == phone_of(clinic.db, alice.account_id)
    assert "Tuesday 3 March 2026" in message.body  # the full date, in branch time
    assert "10:00" in message.body
    sent = [n for n in notifications(clinic.db) if n.type == "booking_confirmation"]
    assert [(n.status, n.account_id) for n in sent] == [("sent", alice.account_id)]


def test_sms_01_pressing_confirm_again_does_not_send_a_second_sms(client, clinic, alice, sms):
    consent(alice)
    hold = alice.hold_at(clinic, 10)
    assert alice.confirm(hold["id"]).status_code == 200
    assert alice.confirm(hold["id"]).json()["already_confirmed"] is True
    assert len(sms.sent) == 1


def test_sms_02_confirming_without_consent_sends_nothing(client, clinic, alice, sms):
    book(alice, clinic, 10)
    assert sms.sent == []
    assert [n.type for n in notifications(clinic.db)] == ["reminder_24h"]  # no confirmation row


def test_sms_03_the_reminder_goes_out_once_24_hours_before(client, clinic, alice, sms, clock):
    consent(alice)
    book(alice, clinic, 10)
    sms.clear()
    due = ist(TOMORROW, 10) - timedelta(hours=24)

    clock.set(due - timedelta(minutes=1))
    assert send_due_reminders(clinic.db, sms, clock.now()) == 0
    assert sms.sent == []

    clock.set(due)
    assert send_due_reminders(clinic.db, sms, clock.now()) == 1
    (message,) = sms.sent
    assert "Tuesday 3 March 2026" in message.body and "10:00" in message.body
    reminder = [n for n in notifications(clinic.db) if n.type == "reminder_24h"][0]
    assert reminder.status == "sent" and reminder.sent_at == due

    clock.advance(hours=1)
    assert send_due_reminders(clinic.db, sms, clock.now()) == 0  # once only
    assert len(sms.sent) == 1


def test_sms_03_two_job_runs_at_once_send_one_reminder(client, clinic, alice, sms, clock):
    from concurrent.futures import ThreadPoolExecutor

    consent(alice)
    book(alice, clinic, 10)
    sms.clear()
    clock.set(ist(TOMORROW, 10) - timedelta(hours=24))
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: send_due_reminders(clinic.db, sms, clock.now()), range(2)))
    assert len(sms.sent) == 1


def test_sms_04_a_cancelled_appointment_gets_no_reminder(client, clinic, alice, sms, clock):
    consent(alice)
    appointment_id = book(alice, clinic, 10)
    sms.clear()
    pending = cancel(alice, appointment_id).json()
    assert confirm(alice, pending["id"]).status_code == 200
    clock.set(ist(TOMORROW, 10) - timedelta(hours=24))
    assert send_due_reminders(clinic.db, sms, clock.now()) == 0
    assert sms.sent == []


def test_sms_04_a_rescheduled_appointment_is_reminded_for_the_new_time_only(
    client, clinic, alice, sms, clock
):
    consent(alice)
    appointment_id = book(alice, clinic, 10)
    sms.clear()
    pending = reschedule(alice, appointment_id, alice.token_for(clinic, DAY_AFTER, 11)).json()
    assert confirm(alice, pending["id"]).status_code == 200

    clock.set(ist(TOMORROW, 10) - timedelta(hours=24))  # the old reminder time
    send_due_reminders(clinic.db, sms, clock.now())
    assert sms.sent == []
    clock.set(ist(DAY_AFTER, 11) - timedelta(hours=24))
    send_due_reminders(clinic.db, sms, clock.now())
    (message,) = sms.sent
    assert "Wednesday 4 March 2026" in message.body and "11:00" in message.body


def test_sms_05_a_reminder_survives_a_worker_and_redis_restart(
    client, clinic, alice, settings, clock, redis_client
):
    consent(alice)
    book(alice, clinic, 10)
    redis_client.flushdb()  # Redis lost everything

    # A new worker process: a new engine and provider, no memory of the old ones.
    restarted_engine = make_engine(settings)
    restarted_sms = FakeSmsProvider(clock)
    try:
        clock.set(ist(TOMORROW, 10) - timedelta(hours=24))
        assert send_due_reminders(restarted_engine, restarted_sms, clock.now()) == 1
    finally:
        restarted_engine.dispose()
    assert len(restarted_sms.sent) == 1


def test_sms_05_the_job_is_a_scheduled_celery_task():
    from app.jobs.celery_app import celery_app

    assert "clinic.send_reminders" in celery_app.tasks
    assert "send-reminders" in celery_app.conf.beat_schedule


def test_sms_06_any_provider_behind_the_interface_works_unchanged(
    client, clinic, alice, clock, settings
):
    class OtherProvider:
        def __init__(self):
            self.log: list[SentSms] = []

        def send(self, to: str, body: str) -> None:
            self.log.append(SentSms(to=to, body=body, sent_at=clock.now()))

    consent(alice)
    book(alice, clinic, 10)
    other = OtherProvider()
    clock.set(ist(TOMORROW, 10) - timedelta(hours=24))
    assert send_due_reminders(clinic.db, other, clock.now()) == 1
    assert len(other.log) == 1


def test_a_provider_failure_leaves_the_reminder_to_retry(client, clinic, alice, clock):
    class Down:
        def send(self, to, body):
            raise RuntimeError("provider unavailable")

    consent(alice)
    book(alice, clinic, 10)
    clock.set(ist(TOMORROW, 10) - timedelta(hours=24))
    assert send_due_reminders(clinic.db, Down(), clock.now()) == 0
    reminder = [n for n in notifications(clinic.db) if n.type == "reminder_24h"][0]
    assert reminder.status == "scheduled"
    working = FakeSmsProvider(clock)
    assert send_due_reminders(clinic.db, working, clock.now()) == 1


def test_a_reminder_for_a_past_appointment_is_not_sent(client, clinic, alice, sms, clock):
    consent(alice)
    book(alice, clinic, 10)
    sms.clear()
    clock.set(ist(TOMORROW, 10) + timedelta(minutes=1))  # the job was down all day
    assert send_due_reminders(clinic.db, sms, clock.now()) == 0
    assert sms.sent == []


def test_prv_11_withdrawing_consent_stops_the_reminders_in_one_call(
    client, clinic, alice, sms, clock
):
    assert consent(alice).json() == {"sms": True}
    book(alice, clinic, 10)
    sms.clear()
    response = consent(alice, given=False)  # one call, as easy as giving it
    assert response.status_code == 200 and response.json() == {"sms": False}
    assert client.get("/account/consent", headers=alice.headers).json() == {"sms": False}

    clock.set(ist(TOMORROW, 10) - timedelta(hours=24))
    send_due_reminders(clinic.db, sms, clock.now())
    assert sms.sent == []
    reminder = [n for n in notifications(clinic.db) if n.type == "reminder_24h"][0]
    assert reminder.status == "skipped"


def test_prv_11_consent_changes_are_audited_without_the_phone(client, clinic, alice):
    consent(alice)
    consent(alice, given=False)
    entries = rows(
        clinic.db, "SELECT * FROM audit_log WHERE action LIKE 'consent.sms%' ORDER BY id"
    )
    assert [e.action for e in entries] == ["consent.sms_given", "consent.sms_withdrawn"]
    assert all(e.actor == f"account:{alice.account_id}" for e in entries)
    assert phone_of(clinic.db, alice.account_id) not in str([(e.before, e.after) for e in entries])


def test_consent_needs_a_signed_in_patient_and_is_per_account(client, clinic, alice, bob, sms):
    assert client.put("/account/consent/sms").status_code == 401
    assert client.get("/account/consent").status_code == 401
    consent(alice)
    assert client.get("/account/consent", headers=bob.headers).json() == {"sms": False}


def clear_phone(db, account_id):
    with db.begin() as conn:
        conn.execute(
            text("UPDATE patient_accounts SET phone = NULL WHERE id = :a"), {"a": account_id}
        )


def test_116_an_account_without_a_phone_gets_no_confirmation_and_no_failed_row(
    client, clinic, alice, sms
):
    consent(alice)
    clear_phone(clinic.db, alice.account_id)
    book(alice, clinic, 10)
    assert sms.sent == []
    assert [n for n in notifications(clinic.db) if n.type == "booking_confirmation"] == []


def test_116_a_reminder_for_an_account_without_a_phone_is_skipped_not_retried(
    client, clinic, alice, sms, clock
):
    attempts = []

    class Counting:
        def send(self, to, body):
            attempts.append(to)

    consent(alice)
    book(alice, clinic, 10)
    clear_phone(clinic.db, alice.account_id)
    clock.set(ist(TOMORROW, 10) - timedelta(hours=24))
    assert send_due_reminders(clinic.db, Counting(), clock.now()) == 0
    reminder = [n for n in notifications(clinic.db) if n.type == "reminder_24h"][0]
    assert reminder.status == "skipped"
    assert attempts == []
