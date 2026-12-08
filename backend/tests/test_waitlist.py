# ruff: noqa: F811  (imported fixtures are used by name as test arguments)
"""The waitlist (plan sections 7, 8.3, 14 Phase 5; Appendix A.3.8: WL-01 to WL-03).

WL-04 (only the Booking Agent may call ``join_waitlist``) and WL-05 (stubbed in the 4-week fast
track) live in the assistant suite. Same clinic and clock as ``test_bookings``: Monday 2026-03-02
09:00 IST, one 30-minute service, one doctor on the morning shift every day. Phones are fakes and
the fake SMS provider captures every message.
"""

from datetime import timedelta

import pytest
from sqlalchemy import text

from tests.factories import make_branch, make_doctor, make_profile, make_service
from tests.staff_helpers import bearer as staff_bearer
from tests.staff_helpers import login as staff_login
from tests.staff_helpers import make_staff
from tests.test_bookings import (  # noqa: F401  (fixtures)
    TOMORROW,
    alice,
    bob,
    clinic,
    ist,
    make_patient,
    rows,
)
from tests.test_reschedule_cancel import (
    DAY_AFTER,
    book,
    cancel,
    confirm,
    stage_reschedule,
)


def consent(patient):
    response = patient.client.put("/account/consent/sms", headers=patient.headers)
    assert response.status_code == 200, response.text


def body_for(patient, clinic, *, start=None, end=None, doctor=None, profile_id=None, **extra):
    body = {
        "profile_id": profile_id or patient.profile_id,
        "branch_id": clinic.branch,
        "service_id": clinic.service,
        "window_start": (start or ist(TOMORROW, 9)).isoformat(),
        "window_end": (end or ist(TOMORROW, 12)).isoformat(),
        **extra,
    }
    if doctor is not None:
        body["doctor_id"] = doctor
    return body


def join(patient, clinic, headers=None, **kwargs):
    return patient.client.post(
        "/waitlist", json=body_for(patient, clinic, **kwargs), headers=headers or patient.headers
    )


def entries(db):
    return rows(db, "SELECT * FROM waitlist ORDER BY id")


def offers(db):
    return rows(db, "SELECT * FROM notifications WHERE type = 'waitlist_offer' ORDER BY id")


def offer_messages(sms):
    return [m for m in sms.sent if "has opened" in m.body]


def cancel_booked(patient, clinic, hour, day=TOMORROW):
    appointment_id = book(patient, clinic, hour, day=day)
    pending = cancel(patient, appointment_id)
    assert pending.status_code == 201, pending.text
    done = confirm(patient, pending.json()["id"])
    assert done.status_code == 200, done.text
    return appointment_id


def phone_of(db, account_id):
    return rows(db, "SELECT phone FROM patient_accounts WHERE id = :a", a=account_id)[0].phone


# ---- WL-01: joining ----


def test_wl_01_a_verified_patient_joins_for_the_right_profile(client, clinic, alice):
    with clinic.db.begin() as conn:
        child = make_profile(conn, alice.account_id, name="Test Child", relationship="child")

    response = join(alice, clinic, doctor=clinic.doctor, profile_id=child)

    assert response.status_code == 201, response.text
    assert response.json()["status"] == "waiting"
    assert response.json()["profile_label"].endswith("(child)")  # a label, never a name
    assert "Test Child" not in response.text
    [entry] = entries(clinic.db)
    assert (entry.account_id, entry.profile_id, entry.branch_id) == (
        alice.account_id,
        child,
        clinic.branch,
    )
    assert (entry.service_id, entry.doctor_id, entry.status) == (
        clinic.service,
        clinic.doctor,
        "waiting",
    )
    assert (entry.window_start, entry.window_end) == (ist(TOMORROW, 9), ist(TOMORROW, 12))
    [audit] = rows(clinic.db, "SELECT * FROM audit_log WHERE action = 'waitlist.joined'")
    assert audit.actor == f"account:{alice.account_id}"


def test_wl_01_the_doctor_is_optional(client, clinic, alice):
    assert join(alice, clinic).status_code == 201
    [entry] = entries(clinic.db)
    assert entry.doctor_id is None


def test_wl_01_joining_twice_for_the_same_window_keeps_one_entry(client, clinic, alice):
    first = join(alice, clinic)
    second = join(alice, clinic)
    assert second.status_code == 201
    assert second.json()["id"] == first.json()["id"]
    assert len(entries(clinic.db)) == 1


def test_wl_01_another_accounts_profile_is_refused(client, clinic, alice, bob):
    response = join(alice, clinic, profile_id=bob.profile_id)
    assert response.status_code == 404
    assert entries(clinic.db) == []


def test_wl_01_a_window_that_is_backwards_past_or_too_short_is_refused(client, clinic, alice):
    backwards = join(alice, clinic, start=ist(TOMORROW, 12), end=ist(TOMORROW, 9))
    past = join(
        alice,
        clinic,
        start=ist(TOMORROW, 9).replace(day=1),
        end=ist(TOMORROW, 9, 30).replace(day=1),
    )
    short = join(alice, clinic, start=ist(TOMORROW, 9), end=ist(TOMORROW, 9, 10))
    assert [r.status_code for r in (backwards, past, short)] == [422, 422, 422]
    assert entries(clinic.db) == []


def test_wl_01_a_time_without_a_timezone_is_refused(client, clinic, alice):
    response = join(alice, clinic, window_start="2026-03-03T09:00:00")
    assert response.status_code == 422


def test_wl_01_an_unknown_service_or_branch_is_refused(client, clinic, alice):
    assert join(alice, clinic, service_id=999999).status_code == 404
    assert join(alice, clinic, branch_id=999999).status_code == 404
    assert entries(clinic.db) == []


def test_wl_01_a_doctor_who_does_not_offer_the_service_there_is_refused(client, clinic, alice):
    with clinic.db.begin() as conn:
        specialty = conn.execute(text("SELECT id FROM specialties LIMIT 1")).scalar_one()
        shift = conn.execute(text("SELECT id FROM shifts LIMIT 1")).scalar_one()
        stranger = make_doctor(
            conn, branch_id=clinic.branch, specialty_id=specialty, shift_id=shift, service_ids=[]
        )
    assert join(alice, clinic, doctor=stranger).status_code == 404
    assert entries(clinic.db) == []


def test_wl_01_the_client_cannot_name_an_account(client, clinic, alice, bob):
    response = join(alice, clinic, account_id=bob.account_id)
    assert response.status_code == 422
    assert entries(clinic.db) == []


def test_wl_01_an_anonymous_caller_is_refused(client, clinic, alice):
    response = client.post("/waitlist", json=body_for(alice, clinic))
    assert response.status_code == 401
    assert entries(clinic.db) == []


# ---- WL-02: an offer when a matching time frees up ----


def test_wl_02_a_matching_cancellation_sends_an_offer_by_sms_with_consent(
    client, clinic, alice, bob, sms
):
    consent(alice)
    join(alice, clinic)

    cancel_booked(bob, clinic, 10)

    [offer] = offer_messages(sms)
    assert offer.to == phone_of(clinic.db, alice.account_id)
    assert "Tuesday 3 March 2026" in offer.body and "10:00" in offer.body  # full date, branch time
    assert "Test Patient" not in offer.body
    [entry] = entries(clinic.db)
    assert entry.status == "offered"
    [note] = offers(clinic.db)
    assert (note.account_id, note.status) == (alice.account_id, "sent")


def test_wl_02_the_offer_is_not_sent_without_sms_consent(client, clinic, alice, bob, sms):
    join(alice, clinic)  # no consent given

    cancel_booked(bob, clinic, 10)

    assert offer_messages(sms) == []
    assert [e.status for e in entries(clinic.db)] == ["waiting"]
    assert offers(clinic.db) == []


def test_wl_02_only_the_first_waiting_patient_is_offered_a_time(
    client, clinic, alice, bob, make_patient, sms
):
    carol = make_patient()
    consent(alice)
    consent(carol)
    join(alice, clinic)
    join(carol, clinic)

    cancel_booked(bob, clinic, 10)

    assert [e.status for e in entries(clinic.db)] == ["offered", "waiting"]
    assert len(offers(clinic.db)) == 1


def test_wl_02_a_patient_without_consent_is_passed_over_for_the_next(
    client, clinic, alice, bob, make_patient, sms
):
    carol = make_patient()
    consent(carol)
    join(alice, clinic)  # first in line, but no SMS consent
    join(carol, clinic)

    cancel_booked(bob, clinic, 10)

    assert [e.status for e in entries(clinic.db)] == ["waiting", "offered"]
    [offer] = offer_messages(sms)
    assert offer.to == phone_of(clinic.db, carol.account_id)


def test_wl_02_an_offered_entry_is_not_offered_again(client, clinic, alice, bob, sms):
    consent(alice)
    join(alice, clinic)

    cancel_booked(bob, clinic, 10)
    cancel_booked(bob, clinic, 11)

    assert len(offers(clinic.db)) == 1


def test_wl_02_a_doctor_specific_entry_matches_that_doctor(client, clinic, alice, bob, sms):
    consent(alice)
    join(alice, clinic, doctor=clinic.doctor)
    cancel_booked(bob, clinic, 10)
    assert [e.status for e in entries(clinic.db)] == ["offered"]


def test_wl_02_the_patients_own_cancellation_is_not_offered_back_to_them(
    client, clinic, alice, sms
):
    consent(alice)
    join(alice, clinic)

    cancel_booked(alice, clinic, 10)

    assert [e.status for e in entries(clinic.db)] == ["waiting"]
    assert offer_messages(sms) == []


def test_wl_02_a_reschedule_frees_the_old_time_and_offers_it(client, clinic, alice, bob, sms):
    consent(alice)
    join(alice, clinic)
    appointment_id = book(bob, clinic, 10)
    pending = stage_reschedule(bob, clinic, appointment_id, 10, day=DAY_AFTER)

    assert confirm(bob, pending["id"]).status_code == 200

    assert [e.status for e in entries(clinic.db)] == ["offered"]
    [offer] = offer_messages(sms)
    assert "Tuesday 3 March 2026" in offer.body and "10:00" in offer.body


def test_wl_02_pressing_confirm_twice_offers_once(client, clinic, alice, bob, make_patient, sms):
    carol = make_patient()
    consent(alice)
    consent(carol)
    join(alice, clinic)
    join(carol, clinic)
    appointment_id = book(bob, clinic, 10)
    pending = cancel(bob, appointment_id).json()

    confirm(bob, pending["id"])
    confirm(bob, pending["id"])

    assert len(offer_messages(sms)) == 1


def test_wl_02_a_staff_cancellation_offers_the_time_too(
    client, clinic, alice, bob, clock, settings, sms
):
    consent(alice)
    join(alice, clinic)
    appointment_id = book(bob, clinic, 10)
    staff = staff_bearer(
        staff_login(client, clock, make_staff(clinic.db, settings, branch_id=clinic.branch))
    )

    done = client.post(f"/staff/appointments/{appointment_id}/cancel", headers=staff)

    assert done.status_code == 200, done.text
    assert [e.status for e in entries(clinic.db)] == ["offered"]
    assert len(offer_messages(sms)) == 1


# ---- WL-03: no match, no offer ----


@pytest.mark.parametrize(
    ("start_hour", "end_hour"),
    [(13, 14), (8, 10)],  # a later window; a window that ends as the freed time starts
    ids=["later", "ends-at-start"],
)
def test_wl_03_a_time_outside_the_window_sends_no_offer(
    client, clinic, alice, bob, sms, start_hour, end_hour
):
    consent(alice)
    join(alice, clinic, start=ist(TOMORROW, start_hour), end=ist(TOMORROW, end_hour))

    cancel_booked(bob, clinic, 10)

    assert [e.status for e in entries(clinic.db)] == ["waiting"]
    assert offers(clinic.db) == []
    assert offer_messages(sms) == []


def test_wl_03_a_time_that_runs_past_the_window_end_sends_no_offer(client, clinic, alice, bob, sms):
    consent(alice)
    join(alice, clinic, start=ist(TOMORROW, 9), end=ist(TOMORROW, 10, 15))
    cancel_booked(bob, clinic, 10)  # 10:00 to 10:30 runs past the window
    assert offer_messages(sms) == []


def test_wl_03_a_different_day_sends_no_offer(client, clinic, alice, bob, sms):
    consent(alice)
    join(alice, clinic)
    cancel_booked(bob, clinic, 10, day=DAY_AFTER)
    assert offer_messages(sms) == []


def test_wl_03_a_different_doctor_sends_no_offer(client, clinic, alice, bob, sms):
    with clinic.db.begin() as conn:
        specialty = conn.execute(text("SELECT id FROM specialties LIMIT 1")).scalar_one()
        shift = conn.execute(text("SELECT id FROM shifts LIMIT 1")).scalar_one()
        other = make_doctor(
            conn,
            branch_id=clinic.branch,
            specialty_id=specialty,
            shift_id=shift,
            service_ids=[clinic.service],
            weekdays=[],  # never bookable, so the freed time is always clinic.doctor's
            name="Dr. Other",
        )
    consent(alice)
    join(alice, clinic, doctor=other)

    cancel_booked(bob, clinic, 10)  # freed by clinic.doctor, not the one asked for

    assert [e.status for e in entries(clinic.db)] == ["waiting"]
    assert offer_messages(sms) == []


def test_wl_03_a_different_service_sends_no_offer(client, clinic, alice, bob, sms):
    consent(alice)
    join(alice, clinic)
    with clinic.db.begin() as conn:
        specialty = conn.execute(text("SELECT id FROM specialties LIMIT 1")).scalar_one()
        other = make_service(conn, specialty, name="Other service")
        conn.execute(text("UPDATE waitlist SET service_id = :s"), {"s": other})

    cancel_booked(bob, clinic, 10)

    assert offer_messages(sms) == []


def test_wl_03_a_different_branch_sends_no_offer(client, clinic, alice, bob, sms):
    with clinic.db.begin() as conn:
        elsewhere = make_branch(conn, "Other Branch")
    consent(alice)
    join(alice, clinic)
    with clinic.db.begin() as conn:
        conn.execute(text("UPDATE waitlist SET branch_id = :b"), {"b": elsewhere})

    cancel_booked(bob, clinic, 10)

    assert offer_messages(sms) == []


def test_wl_03_a_provider_outage_leaves_the_entry_waiting_and_the_cancel_done(
    client, clinic, alice, bob, sms
):
    consent(alice)
    join(alice, clinic)

    def down(to, body):
        raise RuntimeError("provider down")

    sms.send = down
    appointment_id = cancel_booked(bob, clinic, 10)

    assert [e.status for e in entries(clinic.db)] == ["waiting"]
    [note] = offers(clinic.db)
    assert note.status == "failed"
    assert (
        rows(clinic.db, "SELECT status FROM appointments WHERE id = :i", i=appointment_id)[0].status
        == "cancelled"
    )


# ---- an offer is claimed before it is sent, and a staff move offers the freed time ----


def freed_at(clinic, hour, minute=0):
    from app.waitlist import FreedTime

    start = ist(TOMORROW, hour, minute)
    return FreedTime(
        branch_id=clinic.branch,
        doctor_id=clinic.doctor,
        service_id=clinic.service,
        start_at=start,
        end_at=start + timedelta(minutes=30),
    )


def test_wl_02_a_second_cancellation_during_a_send_goes_to_the_next_patient(
    client, clinic, alice, make_patient, sms
):
    """Two cancellations racing: the second runs while the first is still sending."""
    from app.waitlist import offer_freed_time

    carol = make_patient()
    consent(alice)
    consent(carol)
    join(alice, clinic)
    join(carol, clinic)
    now = ist(TOMORROW, 0)
    real_send = sms.send
    nested = []
    racing = []

    def send_then_race(to, body):
        if not racing:
            racing.append(True)  # only the first send is raced
            nested.append(offer_freed_time(clinic.db, sms, freed_at(clinic, 11), now))
        real_send(to, body)

    sms.send = send_then_race

    assert offer_freed_time(clinic.db, sms, freed_at(clinic, 10), now) is True

    assert nested == [True]  # the other worker found the next patient, not the claimed one
    assert sorted(m.to for m in offer_messages(sms)) == sorted(
        [phone_of(clinic.db, alice.account_id), phone_of(clinic.db, carol.account_id)]
    )
    assert [e.status for e in entries(clinic.db)] == ["offered", "offered"]
    assert len(offers(clinic.db)) == 2


def test_wl_02_a_failed_send_returns_the_claimed_entry_to_waiting(client, clinic, alice, sms):
    from app.waitlist import offer_freed_time

    consent(alice)
    join(alice, clinic)

    def down(to, body):
        raise RuntimeError("provider down")

    sms.send = down

    assert offer_freed_time(clinic.db, sms, freed_at(clinic, 10), ist(TOMORROW, 0)) is False

    assert [e.status for e in entries(clinic.db)] == ["waiting"]


def staff_move(client, clinic, clock, settings, appointment_id, start):
    staff = staff_bearer(
        staff_login(client, clock, make_staff(clinic.db, settings, branch_id=clinic.branch))
    )
    return client.post(
        f"/staff/appointments/{appointment_id}/move",
        json={"doctor_id": clinic.doctor, "start_at": start.isoformat()},
        headers=staff,
    )


def test_wl_02_a_staff_move_offers_the_time_it_frees(
    client, clinic, alice, bob, clock, settings, sms
):
    consent(alice)
    join(alice, clinic, start=ist(TOMORROW, 9, 30), end=ist(TOMORROW, 10, 30))
    appointment_id = book(bob, clinic, 10)

    moved = staff_move(client, clinic, clock, settings, appointment_id, ist(TOMORROW, 12))

    assert moved.status_code == 200, moved.text
    assert [e.status for e in entries(clinic.db)] == ["offered"]
    assert len(offer_messages(sms)) == 1


def test_wl_02_a_staff_move_onto_an_overlapping_time_offers_nothing(
    client, clinic, alice, bob, clock, settings, sms
):
    consent(alice)
    join(alice, clinic, start=ist(TOMORROW, 9, 30), end=ist(TOMORROW, 10, 30))
    appointment_id = book(bob, clinic, 10)

    moved = staff_move(client, clinic, clock, settings, appointment_id, ist(TOMORROW, 10, 15))

    assert moved.status_code == 200, moved.text
    assert [e.status for e in entries(clinic.db)] == ["waiting"]
    assert offer_messages(sms) == []
