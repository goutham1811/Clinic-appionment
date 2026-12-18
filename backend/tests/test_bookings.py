"""Hold and confirm a booking (plan sections 6, 7, 8.5, 9.2; Appendix A.3.4: BKG-01 to BKG-15,
BKG-26 to BKG-29).

The clock starts at Monday 2026-03-02 09:00 IST. Each test builds the small clinic it needs: one
branch, one 30-minute service, one doctor on the morning shift every day.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.auth.sessions import create_session
from app.bookings import expire_pending_actions
from tests.factories import (
    make_account,
    make_appointment,
    make_branch,
    make_doctor,
    make_profile,
    make_service,
    make_shift,
    make_specialty,
)

IST = ZoneInfo("Asia/Kolkata")
TODAY = date(2026, 3, 2)
TOMORROW = TODAY + timedelta(days=1)


def ist(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)


@pytest.fixture
def clinic(db):
    with db.begin() as conn:
        branch = make_branch(conn)
        specialty = make_specialty(conn)
        service = make_service(conn, specialty, duration_min=30)
        morning = make_shift(conn, "Morning", time(6, 0), time(14, 0))
        doctor = make_doctor(
            conn, branch_id=branch, specialty_id=specialty, shift_id=morning, service_ids=[service]
        )
    return SimpleNamespace(db=db, branch=branch, service=service, doctor=doctor)


class Patient:
    """One patient account with its own login session (a "device")."""

    def __init__(self, client, db, clock, n: int):
        with db.begin() as conn:
            self.account_id, self.profile_id = make_account(conn, f"+9100001{n:04d}")
        self.db, self.clock, self.client = db, clock, client
        self.headers = self.device()

    def device(self) -> dict[str, str]:
        """Open another session for this account, as a second device would."""
        with self.db.begin() as conn:
            token, _, _ = create_session(conn, self.account_id, self.clock.now())
        return {"Authorization": f"Bearer {token}"}

    def token_for(self, clinic, day: date, hour: int, minute: int = 0, headers=None) -> str:
        response = self.client.get(
            "/availability",
            params={
                "branch_id": clinic.branch,
                "service_id": clinic.service,
                "date_from": day.isoformat(),
            },
            headers=headers or self.headers,
        )
        assert response.status_code == 200, response.text
        want = ist(day, hour, minute).astimezone(UTC)
        for slot in response.json()["slots"]:
            if datetime.fromisoformat(slot["start_at"]) == want:
                return slot["slot_token"]
        raise AssertionError(f"{hour:02d}:{minute:02d} was not offered")

    def offered(self, clinic, day: date, hour: int, minute: int = 0) -> bool:
        try:
            self.token_for(clinic, day, hour, minute)
        except AssertionError:
            return False
        return True

    def hold(self, token: str, profile_id: int | None = None, headers=None):
        return self.client.post(
            "/holds",
            json={"slot_token": token, "profile_id": profile_id or self.profile_id},
            headers=headers or self.headers,
        )

    def hold_at(self, clinic, hour: int, minute: int = 0, day: date = TOMORROW):
        response = self.hold(self.token_for(clinic, day, hour, minute))
        assert response.status_code == 201, response.text
        return response.json()

    def confirm(self, hold_id: int, headers=None):
        return self.client.post(f"/holds/{hold_id}/confirm", headers=headers or self.headers)

    def discard(self, hold_id: int, headers=None):
        return self.client.post(f"/holds/{hold_id}/discard", headers=headers or self.headers)

    def hold_again(self, hold_id: int, headers=None):
        return self.client.post(f"/holds/{hold_id}/hold-again", headers=headers or self.headers)


@pytest.fixture
def make_patient(client, db, clock):
    count = iter(range(1, 1000))
    return lambda: Patient(client, db, clock, next(count))


@pytest.fixture
def alice(make_patient):
    return make_patient()


@pytest.fixture
def bob(make_patient):
    return make_patient()


def rows(db, sql: str, **params):
    with db.connect() as conn:
        return conn.execute(text(sql), params).all()


def appointments(db):
    return rows(db, "SELECT * FROM appointments")


# ---- BKG-01, BKG-02, BKG-03: a hold reserves the time for 5 minutes ----


def test_bkg_01_hold_creates_a_pending_booking_that_reserves_the_time_for_five_minutes(
    client, clinic, alice, clock
):
    token = alice.token_for(clinic, TOMORROW, 10)
    response = alice.hold(token)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["type"] == "booking"
    assert body["status"] == "pending"
    assert body["profile_id"] == alice.profile_id
    assert body["doctor_id"] == clinic.doctor
    assert body["start_at"] == "2026-03-03T04:30:00Z"  # 10:00 IST
    assert body["end_at"] == "2026-03-03T05:00:00Z"
    assert body["expires_at"] == "2026-03-02T03:35:00Z"  # now + 5 minutes
    assert body["label"] == "Tuesday 3 March 2026, 10:00 IST"
    (row,) = rows(
        clinic.db,
        "SELECT * FROM pending_actions WHERE id = :i",
        i=body["id"],
    )
    assert (row.account_id, row.type, row.status) == (alice.account_id, "booking", "pending")
    assert row.expires_at == clock.now() + timedelta(minutes=5)
    assert appointments(clinic.db) == []  # nothing is booked until Confirm


def test_hold_time_follows_the_policy(client, clinic, alice):
    with clinic.db.begin() as conn:
        conn.execute(text("UPDATE policies SET value = '3' WHERE key = 'hold_minutes'"))
    body = alice.hold_at(clinic, 10)
    assert body["expires_at"] == "2026-03-02T03:33:00Z"


def test_bkg_02_a_held_time_is_not_offered_to_another_account(client, clinic, alice, bob):
    assert bob.offered(clinic, TOMORROW, 10)
    alice.hold_at(clinic, 10)
    assert not bob.offered(clinic, TOMORROW, 10)
    assert bob.offered(clinic, TOMORROW, 10, 30)


def test_bkg_03_the_hold_expires_and_the_time_is_open_again(client, clinic, alice, bob, clock):
    alice.hold_at(clinic, 10)
    clock.advance(minutes=4, seconds=59)
    assert not bob.offered(clinic, TOMORROW, 10)
    clock.advance(seconds=1)
    assert bob.offered(clinic, TOMORROW, 10)
    assert bob.hold(bob.token_for(clinic, TOMORROW, 10)).status_code == 201


def test_a_lapsed_hold_that_cleanup_has_not_reached_does_not_block_another_hold(
    client, clinic, alice, bob, clock
):
    alice.hold_at(clinic, 10)
    clock.advance(minutes=6)
    # Alice's row still says "pending" in the database: the cleanup job has not run.
    assert rows(clinic.db, "SELECT status FROM pending_actions")[0].status == "pending"
    assert bob.hold(bob.token_for(clinic, TOMORROW, 10)).status_code == 201
    assert {r.status for r in rows(clinic.db, "SELECT status FROM pending_actions")} == {
        "expired",
        "pending",
    }


# ---- BKG-04, BKG-08: confirm ----


def test_bkg_04_confirm_books_the_appointment_audits_it_and_schedules_the_reminder(
    client, clinic, alice, clock
):
    hold = alice.hold_at(clinic, 10)
    response = alice.confirm(hold["id"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "confirmed"
    assert body["label"] == "Tuesday 3 March 2026, 10:00 IST"
    assert body["already_confirmed"] is False

    (appointment,) = appointments(clinic.db)
    assert appointment.id == body["appointment_id"]
    assert (appointment.account_id, appointment.profile_id) == (alice.account_id, alice.profile_id)
    assert (appointment.doctor_id, appointment.service_id) == (clinic.doctor, clinic.service)
    assert appointment.branch_id == clinic.branch
    assert appointment.start_at == ist(TOMORROW, 10)
    assert appointment.end_at == ist(TOMORROW, 10, 30)
    assert appointment.status == "confirmed"
    assert appointment.created_via == "assistant"

    (pending,) = rows(clinic.db, "SELECT * FROM pending_actions")
    assert pending.status == "confirmed"
    assert pending.appointment_id == appointment.id

    (audit,) = rows(clinic.db, "SELECT * FROM audit_log WHERE action = 'booking.confirmed'")
    assert audit.entity == "appointment"
    assert audit.entity_id == str(appointment.id)
    assert audit.actor == f"account:{alice.account_id}"
    assert audit.at == clock.now()

    (reminder,) = rows(clinic.db, "SELECT * FROM notifications")
    assert (reminder.type, reminder.channel, reminder.status) == (
        "reminder_24h",
        "sms",
        "scheduled",
    )
    assert reminder.account_id == alice.account_id
    assert reminder.appointment_id == appointment.id
    assert reminder.due_at == ist(TOMORROW, 10) - timedelta(hours=24)
    assert reminder.sent_at is None

    # The patient can now read it, and the time is gone for everyone else.
    read = client.get(f"/appointments/{appointment.id}", headers=alice.headers)
    assert read.status_code == 200
    assert read.json()["status"] == "confirmed"


def test_a_booking_less_than_24_hours_ahead_has_no_24_hour_reminder(client, clinic, alice, clock):
    hold = alice.hold_at(clinic, 12, day=TODAY)  # 12:00 today, three hours from now
    assert alice.confirm(hold["id"]).status_code == 200
    assert rows(clinic.db, "SELECT * FROM notifications") == []


def test_bkg_08_pressing_confirm_twice_books_once(client, clinic, alice):
    hold = alice.hold_at(clinic, 10)
    first = alice.confirm(hold["id"])
    second = alice.confirm(hold["id"])
    assert (first.status_code, second.status_code) == (200, 200)
    assert second.json()["appointment_id"] == first.json()["appointment_id"]
    assert second.json()["already_confirmed"] is True
    assert len(appointments(clinic.db)) == 1
    assert len(rows(clinic.db, "SELECT * FROM notifications")) == 1


def test_bkg_08_two_confirms_at_the_same_moment_book_once(client, clinic, alice):
    hold = alice.hold_at(clinic, 10)
    device_two = alice.device()
    with ThreadPoolExecutor(2) as pool:
        futures = [
            pool.submit(alice.confirm, hold["id"], headers)
            for headers in (alice.headers, device_two)
        ]
        results = [f.result() for f in futures]
    assert [r.status_code for r in results] == [200, 200]
    assert len({r.json()["appointment_id"] for r in results}) == 1
    assert len(appointments(clinic.db)) == 1


def test_confirm_belongs_to_the_account_that_holds(client, clinic, alice, bob):
    hold = alice.hold_at(clinic, 10)
    assert bob.confirm(hold["id"]).status_code == 404
    assert bob.discard(hold["id"]).status_code == 404
    assert appointments(clinic.db) == []
    assert alice.confirm(hold["id"]).status_code == 200


def test_the_hold_routes_do_not_touch_a_cancel_or_reschedule_request(client, clinic, alice, bob):
    """A hold id and a staged change id share one id space (pending_actions); the hold routes
    must refuse the change's id as unknown and leave the request and the appointment alone."""
    staged = {}
    for patient, path, body in (
        (alice, "cancel", None),
        (bob, "reschedule", {"slot_token": bob.token_for(clinic, TOMORROW, 12)}),
    ):
        hold = patient.hold_at(clinic, 10 if patient is alice else 11)
        appointment_id = patient.confirm(hold["id"]).json()["appointment_id"]
        response = client.post(
            f"/appointments/{appointment_id}/{path}", json=body, headers=patient.headers
        )
        assert response.status_code == 201, response.text
        staged[path] = (patient, appointment_id, response.json()["id"])

    for patient, appointment_id, pending_id in staged.values():
        assert patient.confirm(pending_id).status_code == 404
        assert patient.discard(pending_id).status_code == 404
        assert patient.hold_again(pending_id).status_code == 404
        (row,) = rows(clinic.db, "SELECT status FROM pending_actions WHERE id = :id", id=pending_id)
        assert row.status == "pending"
        (appointment,) = rows(
            clinic.db, "SELECT status FROM appointments WHERE id = :id", id=appointment_id
        )
        assert appointment.status == "confirmed"
    assert len(appointments(clinic.db)) == 2  # no booking was made from a change request


def test_confirm_needs_a_verified_session(client, clinic, alice):
    hold = alice.hold_at(clinic, 10)
    assert client.post(f"/holds/{hold['id']}/confirm").status_code == 401
    assert client.post(f"/holds/{hold['id']}/discard").status_code == 401
    assert client.post("/holds", json={"slot_token": "x", "profile_id": 1}).status_code == 401
    assert client.get("/pending-action").status_code == 401


# ---- BKG-05, BKG-06, BKG-07: expiry ----


def test_bkg_05_confirm_after_expiry_says_released_rechecks_and_offers_hold_again(
    client, clinic, alice, clock
):
    hold = alice.hold_at(clinic, 10)
    clock.advance(minutes=6)
    response = alice.confirm(hold["id"])
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "hold_expired"
    assert detail["hold_again_available"] is True
    assert detail["pending_action_id"] == hold["id"]
    assert "Tuesday 3 March 2026, 10:00 IST" in detail["message"]
    assert "released" in detail["message"]
    assert appointments(clinic.db) == []
    assert rows(clinic.db, "SELECT status FROM pending_actions")[0].status == "expired"


def test_bkg_06_expired_confirm_when_the_time_was_taken_says_it_is_gone(
    client, clinic, alice, bob, clock
):
    hold = alice.hold_at(clinic, 10)
    clock.advance(minutes=6)
    bob_hold = bob.hold_at(clinic, 10)
    assert bob.confirm(bob_hold["id"]).status_code == 200

    response = alice.confirm(hold["id"])
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "slot_taken"
    assert detail["hold_again_available"] is False
    assert "no longer available" in detail["message"]
    # Never a different slot: Bob's appointment is the only booking.
    (appointment,) = appointments(clinic.db)
    assert appointment.account_id == bob.account_id
    assert alice.hold_again(hold["id"]).status_code == 409


def test_bkg_07_hold_again_makes_a_new_hold_on_the_same_time(client, clinic, alice, bob, clock):
    hold = alice.hold_at(clinic, 10)
    clock.advance(minutes=6)
    assert alice.confirm(hold["id"]).status_code == 409

    again = alice.hold_again(hold["id"])
    assert again.status_code == 201, again.text
    new = again.json()
    assert new["id"] != hold["id"]
    assert (new["doctor_id"], new["start_at"], new["status"]) == (
        hold["doctor_id"],
        hold["start_at"],
        "pending",
    )
    assert new["expires_at"] == "2026-03-02T03:41:00Z"  # a fresh 5 minutes
    assert not bob.offered(clinic, TOMORROW, 10)
    # It counts against the one-pending-action limit.
    assert alice.hold(alice.token_for(clinic, TOMORROW, 11)).status_code == 409
    assert alice.confirm(new["id"]).status_code == 200
    assert len(appointments(clinic.db)) == 1


def test_hold_again_is_refused_while_the_first_hold_is_still_live(client, clinic, alice):
    hold = alice.hold_at(clinic, 10)
    assert alice.hold_again(hold["id"]).status_code == 409
    assert len(rows(clinic.db, "SELECT * FROM pending_actions")) == 1


def test_hold_again_is_refused_for_someone_elses_hold(client, clinic, alice, bob, clock):
    hold = alice.hold_at(clinic, 10)
    clock.advance(minutes=6)
    assert bob.hold_again(hold["id"]).status_code == 404


# ---- BKG-10, BKG-12 to BKG-15 ----


def test_bkg_10_the_database_refuses_an_overlapping_appointment(clinic, alice):
    with clinic.db.begin() as conn:
        make_appointment(
            conn,
            account_id=alice.account_id,
            profile_id=alice.profile_id,
            start_at=ist(TOMORROW, 10),
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )
    with pytest.raises(IntegrityError), clinic.db.begin() as conn:
        make_appointment(
            conn,
            account_id=alice.account_id,
            profile_id=alice.profile_id,
            start_at=ist(TOMORROW, 10, 15),
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )


def test_bkg_12_a_second_hold_from_another_device_is_refused(client, clinic, alice):
    first = alice.hold_at(clinic, 10)
    other_device = alice.device()
    token = alice.token_for(clinic, TOMORROW, 11, headers=other_device)
    response = alice.hold(token, headers=other_device)
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert detail["code"] == "pending_action_exists"
    assert detail["pending_action_id"] == first["id"]
    assert len(rows(clinic.db, "SELECT * FROM pending_actions")) == 1


def test_bkg_13_discarding_a_hold_releases_the_time_at_once(client, clinic, alice, bob):
    hold = alice.hold_at(clinic, 10)
    assert not bob.offered(clinic, TOMORROW, 10)
    response = alice.discard(hold["id"])
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "discarded"
    assert bob.offered(clinic, TOMORROW, 10)
    assert rows(clinic.db, "SELECT status FROM pending_actions")[0].status == "discarded"
    assert len(rows(clinic.db, "SELECT * FROM audit_log WHERE action = 'hold.discarded'")) == 1
    # A discarded hold cannot be confirmed, and Alice may hold again straight away.
    assert alice.confirm(hold["id"]).status_code == 409
    assert alice.hold(alice.token_for(clinic, TOMORROW, 11)).status_code == 201


def test_116_discarding_an_already_confirmed_hold_is_an_idempotent_200(client, clinic, alice):
    hold = alice.hold_at(clinic, 10)
    assert alice.confirm(hold["id"]).status_code == 200
    response = alice.discard(hold["id"])
    assert response.status_code == 200  # captain's decision B, #116: settled holds come back as is
    assert response.json()["status"] == "confirmed"
    assert rows(clinic.db, "SELECT status FROM appointments")[0].status == "confirmed"
    assert rows(clinic.db, "SELECT * FROM audit_log WHERE action = 'hold.discarded'") == []


def test_bkg_14_a_profile_the_account_does_not_own_is_refused(client, clinic, alice, bob):
    token = alice.token_for(clinic, TOMORROW, 10)
    response = alice.hold(token, profile_id=bob.profile_id)
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"
    assert rows(clinic.db, "SELECT * FROM pending_actions") == []
    assert alice.hold(token, profile_id=999999).status_code == 404


def test_bkg_15_a_minor_profile_under_another_guardian_is_refused(client, clinic, alice, bob):
    with clinic.db.begin() as conn:
        child = make_profile(
            conn, bob.account_id, minor=True, consent_at=datetime(2026, 1, 1, tzinfo=UTC)
        )
    response = alice.hold(alice.token_for(clinic, TOMORROW, 10), profile_id=child)
    assert response.status_code == 404
    assert rows(clinic.db, "SELECT * FROM pending_actions") == []
    # The guardian can book the child.
    assert bob.hold(bob.token_for(clinic, TOMORROW, 10), profile_id=child).status_code == 201


def _consent_missing(monkeypatch):
    """The schema forbids a minor without consent, so the server's own check is exercised by
    making the profile lookup report consent as withdrawn."""
    import dataclasses

    from app import bookings

    real = bookings.get_profile

    def without_consent(conn, account_id, profile_id, now):
        profile = real(conn, account_id, profile_id, now)
        return (
            dataclasses.replace(profile, guardian_consent_at=None) if profile.is_minor else profile
        )

    monkeypatch.setattr(bookings, "get_profile", without_consent)


def test_116_hold_slot_refuses_a_minor_without_guardian_consent(client, clinic, alice, monkeypatch):
    with clinic.db.begin() as conn:
        child = make_profile(
            conn, alice.account_id, minor=True, consent_at=datetime(2026, 1, 1, tzinfo=UTC)
        )
    token = alice.token_for(clinic, TOMORROW, 10)
    _consent_missing(monkeypatch)
    response = alice.hold(token, profile_id=child)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "guardian_consent_required"
    assert rows(clinic.db, "SELECT * FROM pending_actions") == []


def test_116_hold_again_refuses_a_minor_without_guardian_consent(
    client, clinic, alice, clock, monkeypatch
):
    with clinic.db.begin() as conn:
        child = make_profile(
            conn, alice.account_id, minor=True, consent_at=datetime(2026, 1, 1, tzinfo=UTC)
        )
    hold = alice.hold(alice.token_for(clinic, TOMORROW, 10), profile_id=child).json()
    clock.advance(minutes=30)  # the hold lapses
    _consent_missing(monkeypatch)
    response = alice.hold_again(hold["id"], headers=alice.device())
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "guardian_consent_required"
    assert len(rows(clinic.db, "SELECT * FROM pending_actions")) == 1  # only the lapsed hold


# ---- BKG-09, BKG-11, BKG-29: concurrency ----


def test_bkg_09_two_accounts_holding_the_same_time_at_once_get_one_hold(client, clinic, alice, bob):
    tokens = {p: p.token_for(clinic, TOMORROW, 10) for p in (alice, bob)}
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(p.hold, token) for p, token in tokens.items()]
        codes = sorted(f.result().status_code for f in futures)
    assert codes == [201, 409]
    assert len(rows(clinic.db, "SELECT * FROM pending_actions WHERE status = 'pending'")) == 1


def test_bkg_29_the_same_account_holding_twice_at_once_gets_one_hold(client, clinic, alice):
    devices = [alice.headers, alice.device()]
    tokens = [alice.token_for(clinic, TOMORROW, 10 + i, headers=h) for i, h in enumerate(devices)]
    with ThreadPoolExecutor(2) as pool:
        futures = [
            pool.submit(alice.hold, t, None, h) for t, h in zip(tokens, devices, strict=True)
        ]
        codes = sorted(f.result().status_code for f in futures)
    assert codes == [201, 409]
    assert len(rows(clinic.db, "SELECT * FROM pending_actions")) == 1


def _expired_hold_meets_another_hold_on_the_same_doctor(
    monkeypatch, clinic, alice, bob, clock, act, stage=None, lapse_minutes=6
):
    """Alice's hold on 10:00 lapsed (or, with ``stage``, her own staged request, which returns
    its JSON). While she acts on it (``act``), Bob holds 11:00 with the
    same doctor. The interleaving that deadlocked when the two paths locked in opposite orders:

    1. Alice's request is just about to take the doctor lock;
    2. Bob's request takes the doctor lock, then marks Alice's lapsed row expired;
    3. only then does Alice's request go on.
    """
    import threading

    from app import bookings

    hold = stage() if stage else alice.hold_at(clinic, 10)
    clock.advance(minutes=lapse_minutes)
    bob_token = bob.token_for(clinic, TOMORROW, 11)

    real_lock_doctor = bookings._lock_doctor
    alice_ready, bob_has_doctor = threading.Event(), threading.Event()
    calls = []

    def lock_doctor(conn, doctor_id):
        # Requests run on the app's own worker threads, so tell them apart by order: Alice's
        # request is the first to ask for the doctor lock, Bob's starts only after that.
        calls.append(doctor_id)
        call = len(calls)
        if call == 1:
            alice_ready.set()
            bob_has_doctor.wait(timeout=10)
        branch = real_lock_doctor(conn, doctor_id)
        if call == 2:
            bob_has_doctor.set()
        return branch

    monkeypatch.setattr(bookings, "_lock_doctor", lock_doctor)

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(act, hold["id"])
        assert alice_ready.wait(timeout=10)
        second = pool.submit(bob.hold, bob_token)
        # A deadlock makes Postgres abort one side after ``deadlock_timeout`` (1 second).
        alice_response, bob_response = first.result(timeout=30), second.result(timeout=30)
    assert bob_response.status_code == 201, bob_response.text
    return hold, alice_response


def test_confirming_an_expired_hold_while_another_hold_is_taken_does_not_deadlock(
    monkeypatch, client, clinic, alice, bob, clock
):
    hold, response = _expired_hold_meets_another_hold_on_the_same_doctor(
        monkeypatch, clinic, alice, bob, clock, alice.confirm
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "hold_expired"
    assert appointments(clinic.db) == []


def test_holding_again_while_another_hold_is_taken_does_not_deadlock(
    monkeypatch, client, clinic, alice, bob, clock
):
    hold, response = _expired_hold_meets_another_hold_on_the_same_doctor(
        monkeypatch, clinic, alice, bob, clock, alice.hold_again
    )
    assert response.status_code == 201, response.text
    assert response.json()["id"] != hold["id"]
    live = rows(clinic.db, "SELECT account_id FROM pending_actions WHERE status = 'pending'")
    assert {r.account_id for r in live} == {alice.account_id, bob.account_id}


def test_bkg_11_fifty_parallel_holds_and_confirms_never_double_book(client, clinic, make_patient):
    patients = [make_patient() for _ in range(50)]
    times = [(10, 0), (10, 30), (11, 0), (11, 15), (11, 30)]  # overlapping neighbours included
    plans = [
        (patient, patient.token_for(clinic, TOMORROW, *times[i % len(times)]))
        for i, patient in enumerate(patients)
    ]

    def book(plan):
        patient, token = plan
        held = patient.hold(token)
        if held.status_code != 201:
            return held.status_code, None
        confirmed = patient.confirm(held.json()["id"])
        return confirmed.status_code, confirmed.json().get("appointment_id")

    with ThreadPoolExecutor(25) as pool:
        results = list(pool.map(book, plans))

    assert {code for code, _ in results} <= {200, 409}
    booked = [appointment_id for code, appointment_id in results if code == 200]
    assert 1 <= len(booked) <= 4  # 11:00 and 11:15 overlap, so at most four of the five fit
    assert len(appointments(clinic.db)) == len(booked)
    overlaps = rows(
        clinic.db,
        "SELECT 1 FROM appointments a JOIN appointments b "
        "ON a.id < b.id AND a.doctor_id = b.doctor_id "
        "AND tstzrange(a.start_at, a.end_at) && tstzrange(b.start_at, b.end_at)",
    )
    assert overlaps == []
    assert (
        rows(
            clinic.db,
            "SELECT count(*) AS n FROM pending_actions WHERE status = 'pending'",
        )[0].n
        == 0
    )


# ---- BKG-26, BKG-27: Postgres is authoritative ----


def test_bkg_26_flushing_redis_loses_nothing(client, clinic, alice, redis_client):
    hold = alice.hold_at(clinic, 10)
    redis_client.flushdb()  # this test's database only
    assert alice.client.get("/pending-action", headers=alice.headers).json()["id"] == hold["id"]
    response = alice.confirm(hold["id"])
    assert response.status_code == 200, response.text
    assert len(appointments(clinic.db)) == 1


def test_bkg_27_the_cleanup_job_marks_expired_holds_and_frees_their_reservations(
    client, clinic, alice, bob, clock
):
    alice_hold = alice.hold_at(clinic, 10)
    clock.advance(minutes=3)
    bob_hold = bob.hold_at(clinic, 11)
    clock.advance(minutes=3)  # Alice's hold lapsed, Bob's has not

    assert expire_pending_actions(clinic.db, clock.now()) == 1
    status = {r.id: r.status for r in rows(clinic.db, "SELECT id, status FROM pending_actions")}
    assert status == {alice_hold["id"]: "expired", bob_hold["id"]: "pending"}
    assert expire_pending_actions(clinic.db, clock.now()) == 0  # nothing left to do
    assert bob.offered(clinic, TOMORROW, 10)
    # Bob's confirm still works; Alice's does not.
    assert bob.confirm(bob_hold["id"]).status_code == 200
    assert alice.confirm(alice_hold["id"]).status_code == 409


# ---- BKG-28 and the other ways a hold can be refused ----


@pytest.mark.parametrize("bad", ["", "garbage", "a.b", "...", "é.é"])
def test_bkg_28_an_unknown_or_malformed_slot_token_is_refused(client, clinic, alice, bad):
    response = alice.hold(bad)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid_slot_token"
    assert rows(clinic.db, "SELECT * FROM pending_actions") == []


def test_bkg_28_a_tampered_slot_token_is_refused(client, clinic, alice):
    token = alice.token_for(clinic, TOMORROW, 10)
    body, signature = token.split(".")
    forged = f"{body}.{signature[:-2]}AA"
    assert alice.hold(forged).status_code == 422


def test_a_slot_token_from_another_session_is_refused(client, clinic, alice, bob):
    token = bob.token_for(clinic, TOMORROW, 10)
    assert alice.hold(token).status_code == 422
    # Even the same account, from a different session, cannot use it.
    assert alice.hold(token, headers=alice.device()).status_code == 422
    assert rows(clinic.db, "SELECT * FROM pending_actions") == []


def test_an_expired_slot_token_is_refused(client, clinic, alice, clock):
    token = alice.token_for(clinic, TOMORROW, 10)
    clock.advance(minutes=11)
    assert alice.hold(token).status_code == 422


def test_a_time_that_has_since_been_taken_is_refused(client, clinic, alice, bob):
    token = alice.token_for(clinic, TOMORROW, 10)
    with clinic.db.begin() as conn:
        make_appointment(
            conn,
            account_id=bob.account_id,
            profile_id=bob.profile_id,
            start_at=ist(TOMORROW, 10),
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )
    response = alice.hold(token)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "slot_unavailable"
    assert rows(clinic.db, "SELECT * FROM pending_actions") == []


def test_a_time_that_has_since_become_time_off_is_refused(client, clinic, alice):
    token = alice.token_for(clinic, TOMORROW, 10)
    with clinic.db.begin() as conn:
        conn.execute(
            text("INSERT INTO time_off (doctor_id, start_at, end_at) VALUES (:d, :s, :e)"),
            {"d": clinic.doctor, "s": ist(TOMORROW, 9), "e": ist(TOMORROW, 12)},
        )
    assert alice.hold(token).status_code == 409


def test_a_hold_respects_the_buffer_after_a_neighbouring_appointment(client, clinic, alice, bob):
    with clinic.db.begin() as conn:
        conn.execute(
            text("UPDATE services SET buffer_min = 15 WHERE id = :s"), {"s": clinic.service}
        )
    token = alice.token_for(clinic, TOMORROW, 11)
    # Bob holds 10:30 to 11:00; its 15-minute buffer runs to 11:15, so 11:00 must be refused
    # even though the two times do not overlap.
    with clinic.db.begin() as conn:
        make_appointment(
            conn,
            account_id=bob.account_id,
            profile_id=bob.profile_id,
            start_at=ist(TOMORROW, 10, 30),
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )
    assert alice.hold(token).status_code == 409


def test_a_stale_hold_for_the_same_time_cannot_be_confirmed_into_a_double_booking(
    client, clinic, alice, bob
):
    """A time booked straight into the table (as staff might) never produces two bookings."""
    hold = alice.hold_at(clinic, 10)
    with clinic.db.begin() as conn:
        make_appointment(
            conn,
            account_id=bob.account_id,
            profile_id=bob.profile_id,
            start_at=ist(TOMORROW, 10),
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )
    response = alice.confirm(hold["id"])
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "slot_taken"
    assert len(appointments(clinic.db)) == 1


def test_the_current_pending_action_is_readable_from_any_device(client, clinic, alice):
    assert alice.client.get("/pending-action", headers=alice.headers).json() is None
    hold = alice.hold_at(clinic, 10)
    other_device = alice.device()
    seen = client.get("/pending-action", headers=other_device).json()
    assert seen["id"] == hold["id"]
    assert seen["type"] == "booking"
    assert seen["profile_label"] == "Profile 1 (self)"
    assert "Test Patient" not in str(seen)  # names stay out of responses
    alice.confirm(hold["id"])
    assert client.get("/pending-action", headers=other_device).json() is None


def test_an_overnight_time_keeps_its_real_date(client, db, make_patient):
    with db.begin() as conn:
        branch = make_branch(conn)
        specialty = make_specialty(conn)
        service = make_service(conn, specialty)
        overnight = make_shift(conn, "Overnight", time(22, 0), time(6, 0))
        doctor = make_doctor(
            conn,
            branch_id=branch,
            specialty_id=specialty,
            shift_id=overnight,
            service_ids=[service],
        )
    clinic = SimpleNamespace(db=db, branch=branch, service=service, doctor=doctor)
    patient = make_patient()
    hold = patient.hold_at(clinic, 0, 30, day=date(2026, 3, 4))  # the night of 3 to 4 March
    assert hold["label"] == "Wednesday 4 March 2026, 00:30 IST"
    assert hold["start_at"] == "2026-03-03T19:00:00Z"
