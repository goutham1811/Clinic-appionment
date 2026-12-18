# ruff: noqa: F811  (the imported fixtures are used by name as test arguments)
"""Reschedule and cancel with pending actions (plan sections 9.3, 9.4; Appendix A.3.4: BKG-16 to
BKG-25).

Same clinic and clock as ``test_bookings``: Monday 2026-03-02 09:00 IST, one 30-minute service,
one doctor on the morning shift every day.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import time, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.changes import _still_taken
from tests.factories import make_appointment, make_doctor, make_shift
from tests.test_bookings import (  # noqa: F401  (fixtures)
    TODAY,
    TOMORROW,
    _expired_hold_meets_another_hold_on_the_same_doctor,
    alice,
    appointments,
    bob,
    clinic,
    ist,
    make_patient,
    rows,
)

DAY_AFTER = TOMORROW + timedelta(days=1)


def book(patient, clinic, hour, day=TOMORROW):
    """Book and confirm a time; returns the appointment id."""
    hold = patient.hold_at(clinic, hour, day=day)
    response = patient.confirm(hold["id"])
    assert response.status_code == 200, response.text
    return response.json()["appointment_id"]


def post(patient, path, **kwargs):
    return patient.client.post(path, headers=kwargs.pop("headers", patient.headers), **kwargs)


def reschedule(patient, appointment_id, token, headers=None):
    return post(
        patient,
        f"/appointments/{appointment_id}/reschedule",
        json={"slot_token": token},
        headers=headers or patient.headers,
    )


def cancel(patient, appointment_id, headers=None):
    return post(
        patient, f"/appointments/{appointment_id}/cancel", headers=headers or patient.headers
    )


def confirm(patient, pending_id, headers=None):
    return post(
        patient, f"/pending-actions/{pending_id}/confirm", headers=headers or patient.headers
    )


def discard(patient, pending_id, headers=None):
    return post(
        patient, f"/pending-actions/{pending_id}/discard", headers=headers or patient.headers
    )


def appointment(db, appointment_id):
    (row,) = rows(db, "SELECT * FROM appointments WHERE id = :id", id=appointment_id)
    return row


def stage_reschedule(patient, clinic, appointment_id, hour, day=TOMORROW):
    response = reschedule(patient, appointment_id, patient.token_for(clinic, day, hour))
    assert response.status_code == 201, response.text
    return response.json()


# ---- BKG-16 to BKG-19: cancel ----


def test_bkg_16_staging_a_cancel_waits_ten_minutes_and_reserves_nothing(
    client, clinic, alice, bob, clock
):
    appointment_id = book(alice, clinic, 10)
    response = cancel(alice, appointment_id)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["type"] == "cancel"
    assert body["status"] == "pending"
    assert body["label"] == "Tuesday 3 March 2026, 10:00 IST"
    assert body["expires_at"] == (clock.now() + timedelta(minutes=10)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )

    (pending,) = rows(clinic.db, "SELECT * FROM pending_actions WHERE type = 'cancel'")
    assert pending.appointment_id == appointment_id
    assert (pending.start_at, pending.end_at) == (None, None)  # reserves nothing
    assert appointment(clinic.db, appointment_id).status == "confirmed"
    assert not bob.offered(clinic, TOMORROW, 10)  # the appointment still holds the time


def test_bkg_17_confirming_a_cancel_cancels_releases_the_time_and_audits(
    client, clinic, alice, bob, clock
):
    appointment_id = book(alice, clinic, 10)
    pending = cancel(alice, appointment_id).json()
    response = confirm(alice, pending["id"])
    assert response.status_code == 200, response.text
    assert response.json()["appointment_id"] == appointment_id
    assert response.json()["type"] == "cancel"

    assert appointment(clinic.db, appointment_id).status == "cancelled"
    assert bob.offered(clinic, TOMORROW, 10)
    (audit,) = rows(clinic.db, "SELECT * FROM audit_log WHERE action = 'appointment.cancelled'")
    assert audit.entity_id == str(appointment_id)
    assert audit.actor == f"account:{alice.account_id}"
    (reminder,) = rows(clinic.db, "SELECT * FROM notifications")
    assert reminder.status == "cancelled"  # no reminder for a cancelled appointment

    # Pressing Confirm again is harmless.
    again = confirm(alice, pending["id"])
    assert again.status_code == 200
    assert again.json()["already_confirmed"] is True
    assert (
        len(rows(clinic.db, "SELECT * FROM audit_log WHERE action = 'appointment.cancelled'")) == 1
    )


def test_bkg_18_cancelling_an_appointment_that_has_started_is_refused(client, clinic, alice):
    with clinic.db.begin() as conn:
        started = make_appointment(
            conn,
            account_id=alice.account_id,
            profile_id=alice.profile_id,
            start_at=ist(TODAY, 8, 30),  # 08:30, and it is 09:00
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )
    response = cancel(alice, started)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "not_changeable"
    assert rows(clinic.db, "SELECT * FROM pending_actions") == []
    assert appointment(clinic.db, started).status == "confirmed"


def test_bkg_19_cancelling_one_minute_before_the_start_is_allowed(client, clinic, alice):
    with clinic.db.begin() as conn:
        soon = make_appointment(
            conn,
            account_id=alice.account_id,
            profile_id=alice.profile_id,
            start_at=ist(TODAY, 9, 1),
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )
    pending = cancel(alice, soon)
    assert pending.status_code == 201, pending.text
    assert confirm(alice, pending.json()["id"]).status_code == 200
    assert appointment(clinic.db, soon).status == "cancelled"


def test_a_cancel_that_is_confirmed_after_the_start_changes_nothing(client, clinic, alice, clock):
    with clinic.db.begin() as conn:
        soon = make_appointment(
            conn,
            account_id=alice.account_id,
            profile_id=alice.profile_id,
            start_at=ist(TODAY, 9, 5),
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )
    pending = cancel(alice, soon).json()
    clock.advance(minutes=6)  # the appointment has now started
    response = confirm(alice, pending["id"])
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "request_not_allowed"
    assert appointment(clinic.db, soon).status == "confirmed"


def _appointment_at(clinic, patient, start_at):
    with clinic.db.begin() as conn:
        return make_appointment(
            conn,
            account_id=patient.account_id,
            profile_id=patient.profile_id,
            start_at=start_at,
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )


def test_bkg_18_cancelling_at_the_exact_start_time_is_refused(client, clinic, alice):
    starting = _appointment_at(clinic, alice, ist(TODAY, 9))  # it is 09:00 now
    response = cancel(alice, starting)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "not_changeable"
    assert rows(clinic.db, "SELECT * FROM pending_actions") == []
    assert appointment(clinic.db, starting).status == "confirmed"


# ---- BKG-20 to BKG-24: reschedule ----


def test_bkg_20_staging_a_reschedule_reserves_the_new_time_and_leaves_the_original(
    client, clinic, alice, bob, clock
):
    appointment_id = book(alice, clinic, 10)
    before = appointment(clinic.db, appointment_id)
    new_token = alice.token_for(clinic, DAY_AFTER, 11)
    response = reschedule(alice, appointment_id, new_token)
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["type"] == "reschedule"
    assert body["label"] == "Wednesday 4 March 2026, 11:00 IST"
    assert body["expires_at"] == (clock.now() + timedelta(minutes=10)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )

    assert appointment(clinic.db, appointment_id) == before  # untouched
    assert not bob.offered(clinic, DAY_AFTER, 11)  # the new time is reserved
    assert not bob.offered(clinic, TOMORROW, 10)  # and the old one is still held


def test_bkg_21_confirming_a_reschedule_swaps_atomically(client, clinic, alice, bob, clock):
    appointment_id = book(alice, clinic, 10)
    pending = stage_reschedule(alice, clinic, appointment_id, 11, day=DAY_AFTER)
    response = confirm(alice, pending["id"])
    assert response.status_code == 200, response.text
    assert response.json()["appointment_id"] == appointment_id
    assert response.json()["label"] == "Wednesday 4 March 2026, 11:00 IST"

    (row,) = appointments(clinic.db)  # the same appointment, moved
    assert row.id == appointment_id
    assert (row.start_at, row.end_at) == (ist(DAY_AFTER, 11), ist(DAY_AFTER, 11, 30))
    assert row.reschedule_count == 1
    assert row.status == "confirmed"
    assert bob.offered(clinic, TOMORROW, 10)  # the old time is released
    (audit,) = rows(clinic.db, "SELECT * FROM audit_log WHERE action = 'appointment.rescheduled'")
    assert audit.entity_id == str(appointment_id)

    old, new = rows(clinic.db, "SELECT * FROM notifications ORDER BY id")
    assert old.status == "cancelled"
    assert (new.status, new.due_at) == ("scheduled", ist(DAY_AFTER, 11) - timedelta(hours=24))

    again = confirm(alice, pending["id"])
    assert again.status_code == 200
    assert again.json()["already_confirmed"] is True
    assert appointments(clinic.db)[0].reschedule_count == 1


def test_bkg_22_a_reschedule_whose_new_time_is_taken_leaves_the_original_intact(
    client, clinic, alice, bob, clock
):
    appointment_id = book(alice, clinic, 10)
    before = appointment(clinic.db, appointment_id)
    pending = stage_reschedule(alice, clinic, appointment_id, 11, day=DAY_AFTER)
    with clinic.db.begin() as conn:  # a booking that got past the reservation (e.g. the portal)
        make_appointment(
            conn,
            account_id=bob.account_id,
            profile_id=bob.profile_id,
            start_at=ist(DAY_AFTER, 11),
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )
    response = confirm(alice, pending["id"])
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "request_slot_taken"

    assert appointment(clinic.db, appointment_id) == before
    assert before.reschedule_count == 0
    (row,) = rows(clinic.db, "SELECT status FROM pending_actions WHERE id = :id", id=pending["id"])
    assert row.status == "expired"
    assert rows(clinic.db, "SELECT * FROM audit_log WHERE action = 'appointment.rescheduled'") == []


def test_bkg_23_a_third_reschedule_is_refused(client, clinic, alice):
    appointment_id = book(alice, clinic, 10)
    for hour in (11, 12):
        pending = stage_reschedule(alice, clinic, appointment_id, hour)
        assert confirm(alice, pending["id"]).status_code == 200
    assert appointment(clinic.db, appointment_id).reschedule_count == 2

    response = reschedule(alice, appointment_id, alice.token_for(clinic, TOMORROW, 13))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "reschedule_limit_reached"
    assert appointment(clinic.db, appointment_id).start_at == ist(TOMORROW, 12)


def test_the_reschedule_limit_follows_the_policy(client, clinic, alice):
    with clinic.db.begin() as conn:
        conn.execute(text("UPDATE policies SET value = '1'::jsonb WHERE key = 'max_reschedules'"))
    appointment_id = book(alice, clinic, 10)
    pending = stage_reschedule(alice, clinic, appointment_id, 11)
    assert confirm(alice, pending["id"]).status_code == 200
    response = reschedule(alice, appointment_id, alice.token_for(clinic, TOMORROW, 12))
    assert response.status_code == 409


def test_bkg_24_rescheduling_an_appointment_that_has_started_is_refused(client, clinic, alice):
    with clinic.db.begin() as conn:
        started = make_appointment(
            conn,
            account_id=alice.account_id,
            profile_id=alice.profile_id,
            start_at=ist(TODAY, 8, 30),
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )
    response = reschedule(alice, started, alice.token_for(clinic, TOMORROW, 11))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "not_changeable"
    assert rows(clinic.db, "SELECT * FROM pending_actions") == []


def test_bkg_24_rescheduling_at_the_exact_start_time_is_refused(client, clinic, alice):
    starting = _appointment_at(clinic, alice, ist(TODAY, 9))  # it is 09:00 now
    response = reschedule(alice, starting, alice.token_for(clinic, TOMORROW, 11))
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "not_changeable"
    assert rows(clinic.db, "SELECT * FROM pending_actions") == []


def test_a_reschedule_that_is_confirmed_after_the_start_changes_nothing(
    client, clinic, alice, bob, clock
):
    soon = _appointment_at(clinic, alice, ist(TODAY, 9, 5))
    before = appointment(clinic.db, soon)
    pending = stage_reschedule(alice, clinic, soon, 11)
    clock.advance(minutes=6)  # the appointment has now started
    response = confirm(alice, pending["id"])
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "request_not_allowed"

    assert appointment(clinic.db, soon) == before
    (row,) = rows(clinic.db, "SELECT status FROM pending_actions WHERE id = :id", id=pending["id"])
    assert row.status == "expired"
    assert bob.offered(clinic, TOMORROW, 11)  # the staged new time is released
    assert rows(clinic.db, "SELECT * FROM audit_log WHERE action = 'appointment.rescheduled'") == []


def test_a_reschedule_to_a_different_doctor_moves_the_appointment_to_that_doctor(
    client, clinic, alice, bob
):
    with clinic.db.begin() as conn:
        specialty = conn.execute(
            text("SELECT specialty_id FROM doctors WHERE id = :d"), {"d": clinic.doctor}
        ).scalar_one()
        afternoon = make_shift(conn, "Afternoon", time(14, 0), time(22, 0))
        other = make_doctor(
            conn,
            branch_id=clinic.branch,
            specialty_id=specialty,
            shift_id=afternoon,
            service_ids=[clinic.service],
            name="Dr. Other",
        )
    appointment_id = book(alice, clinic, 10)
    pending = stage_reschedule(alice, clinic, appointment_id, 15)  # only the other doctor works
    assert pending["doctor_id"] == other
    assert not bob.offered(clinic, TOMORROW, 15)  # the other doctor's time is reserved

    response = confirm(alice, pending["id"])
    assert response.status_code == 200, response.text
    row = appointment(clinic.db, appointment_id)
    assert (row.doctor_id, row.branch_id) == (other, clinic.branch)
    assert (row.start_at, row.end_at) == (ist(TOMORROW, 15), ist(TOMORROW, 15, 30))
    assert row.reschedule_count == 1
    assert bob.offered(clinic, TOMORROW, 10)  # the first doctor's time is free again
    assert not bob.offered(clinic, TOMORROW, 15)
    (audit,) = rows(clinic.db, "SELECT * FROM audit_log WHERE action = 'appointment.rescheduled'")
    assert (audit.before["doctor_id"], audit.after["doctor_id"]) == (clinic.doctor, other)


def test_the_reschedule_audit_records_the_same_fields_before_and_after(client, clinic, alice):
    appointment_id = book(alice, clinic, 10)
    pending = stage_reschedule(alice, clinic, appointment_id, 11, day=DAY_AFTER)
    assert confirm(alice, pending["id"]).status_code == 200

    (audit,) = rows(clinic.db, "SELECT * FROM audit_log WHERE action = 'appointment.rescheduled'")
    assert audit.before == {
        "start_at": "2026-03-03T04:30:00+00:00",
        "end_at": "2026-03-03T05:00:00+00:00",
        "doctor_id": clinic.doctor,
        "reschedule_count": 0,
    }
    assert audit.after == {
        "start_at": "2026-03-04T05:30:00+00:00",
        "end_at": "2026-03-04T06:00:00+00:00",
        "doctor_id": clinic.doctor,
        "pending_action_id": pending["id"],
        "reschedule_count": 1,
    }
    # The pending action is what caused the change, so only "after" names it.
    assert set(audit.before) == set(audit.after) - {"pending_action_id"}


def _span(doctor_id, start_hour, start_minute, end_hour, end_minute):
    return SimpleNamespace(
        doctor_id=doctor_id,
        start_at=ist(TOMORROW, start_hour, start_minute),
        end_at=ist(TOMORROW, end_hour, end_minute),
    )


@pytest.mark.parametrize(
    ("kind", "new", "expected"),
    [
        ("reschedule", _span(1, 10, 15, 10, 45), True),  # overlaps the old time, same doctor
        ("reschedule", _span(1, 9, 45, 10, 15), True),  # overlaps its start
        ("reschedule", _span(1, 10, 0, 10, 30), True),  # the very same time
        ("reschedule", _span(1, 10, 30, 11, 0), False),  # starts as the old time ends
        ("reschedule", _span(1, 9, 30, 10, 0), False),  # ends as the old time starts
        ("reschedule", _span(2, 10, 15, 10, 45), False),  # overlaps, but another doctor
        ("cancel", _span(1, 10, 15, 10, 45), False),  # a cancel always frees the time
    ],
)
def test_the_old_time_is_still_taken_only_when_the_new_time_overlaps_it_on_the_same_doctor(
    kind, new, expected
):
    old = _span(1, 10, 0, 10, 30)
    assert _still_taken(kind, new, old) is expected


# ---- BKG-25: expiry ----


def test_bkg_25_an_unconfirmed_reschedule_expires_and_releases_the_new_time(
    client, clinic, alice, bob, clock
):
    appointment_id = book(alice, clinic, 10)
    before = appointment(clinic.db, appointment_id)
    pending = stage_reschedule(alice, clinic, appointment_id, 11, day=DAY_AFTER)
    clock.advance(minutes=9)
    assert not bob.offered(clinic, DAY_AFTER, 11)
    clock.advance(minutes=1)  # ten minutes in
    assert bob.offered(clinic, DAY_AFTER, 11)

    response = confirm(alice, pending["id"])
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "request_expired"
    assert "hold_again_available" not in response.json()["detail"]
    assert appointment(clinic.db, appointment_id) == before


def test_bkg_25_an_unconfirmed_cancel_expires_and_changes_nothing(client, clinic, alice, clock):
    appointment_id = book(alice, clinic, 10)
    pending = cancel(alice, appointment_id).json()
    clock.advance(minutes=10)
    response = confirm(alice, pending["id"])
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "request_expired"
    assert appointment(clinic.db, appointment_id).status == "confirmed"
    # The patient can stage a new request straight away.
    assert cancel(alice, appointment_id).status_code == 201


# ---- discard, ownership and the one-per-account rule ----


def test_discarding_a_reschedule_releases_the_new_time_at_once(client, clinic, alice, bob):
    appointment_id = book(alice, clinic, 10)
    pending = stage_reschedule(alice, clinic, appointment_id, 11, day=DAY_AFTER)
    response = discard(alice, pending["id"])
    assert response.status_code == 200
    assert response.json()["status"] == "discarded"
    assert bob.offered(clinic, DAY_AFTER, 11)
    assert appointment(clinic.db, appointment_id).start_at == ist(TOMORROW, 10)
    assert confirm(alice, pending["id"]).status_code == 409


def test_a_second_pending_action_is_refused(client, clinic, alice):
    appointment_id = book(alice, clinic, 10)
    first = cancel(alice, appointment_id)
    assert first.status_code == 201
    second = reschedule(alice, appointment_id, alice.token_for(clinic, TOMORROW, 11))
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "pending_action_exists"
    assert second.json()["detail"]["pending_action_id"] == first.json()["id"]
    assert cancel(alice, appointment_id).status_code == 409


def test_another_accounts_appointment_and_request_are_not_found(client, clinic, alice, bob):
    appointment_id = book(alice, clinic, 10)
    assert cancel(bob, appointment_id).status_code == 404
    assert reschedule(bob, appointment_id, bob.token_for(clinic, TOMORROW, 11)).status_code == 404
    pending = cancel(alice, appointment_id).json()
    assert confirm(bob, pending["id"]).status_code == 404
    assert discard(bob, pending["id"]).status_code == 404
    assert appointment(clinic.db, appointment_id).status == "confirmed"


def test_confirm_and_discard_do_not_touch_booking_holds(client, clinic, alice):
    hold = alice.hold_at(clinic, 10)
    assert confirm(alice, hold["id"]).status_code == 404
    assert discard(alice, hold["id"]).status_code == 404
    assert alice.confirm(hold["id"]).status_code == 200  # its own button still works


def test_these_routes_need_a_verified_session(client, clinic, alice):
    appointment_id = book(alice, clinic, 10)
    token = alice.token_for(clinic, TOMORROW, 11)
    assert client.post(f"/appointments/{appointment_id}/cancel").status_code == 401
    assert (
        client.post(
            f"/appointments/{appointment_id}/reschedule", json={"slot_token": token}
        ).status_code
        == 401
    )
    assert client.post("/pending-actions/1/confirm").status_code == 401
    assert client.post("/pending-actions/1/discard").status_code == 401


def test_a_reschedule_body_names_only_a_slot_token(client, clinic, alice):
    appointment_id = book(alice, clinic, 10)
    token = alice.token_for(clinic, TOMORROW, 11)
    response = post(
        alice,
        f"/appointments/{appointment_id}/reschedule",
        json={"slot_token": token, "account_id": 999},
    )
    assert response.status_code == 422


@pytest.mark.parametrize("bad", ["", "garbage", "a.b.c"])
def test_a_reschedule_with_a_bad_slot_token_is_refused(client, clinic, alice, bad):
    appointment_id = book(alice, clinic, 10)
    response = reschedule(alice, appointment_id, bad)
    assert response.status_code == 422
    assert appointment(clinic.db, appointment_id).reschedule_count == 0


def test_a_slot_token_for_another_service_is_refused(client, db, clinic, alice):
    from tests.factories import make_service, make_specialty

    appointment_id = book(alice, clinic, 10)
    with db.begin() as conn:
        other = make_service(conn, make_specialty(conn, name="Other"), duration_min=30)
        conn.execute(
            text("INSERT INTO doctor_services (doctor_id, service_id) VALUES (:d, :s)"),
            {"d": clinic.doctor, "s": other},
        )
    clinic.service = other
    token = alice.token_for(clinic, TOMORROW, 11)
    response = reschedule(alice, appointment_id, token)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "slot_unavailable"


def test_two_confirms_at_the_same_moment_apply_once(client, clinic, alice):
    appointment_id = book(alice, clinic, 10)
    pending = stage_reschedule(alice, clinic, appointment_id, 11)
    devices = [alice.headers, alice.device()]
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(confirm, alice, pending["id"], h) for h in devices]
        assert [f.result().status_code for f in futures] == [200, 200]
    assert appointment(clinic.db, appointment_id).reschedule_count == 1


# ---- lock order (issue #71): account, then doctor, then the pending row ----


@pytest.mark.parametrize("act_name", ["confirm", "discard"])
def test_acting_on_a_lapsed_reschedule_while_another_hold_is_taken_does_not_deadlock(
    monkeypatch, client, clinic, alice, bob, clock, act_name
):
    """Alice's staged reschedule (to 10:00) lapsed; Bob holds 11:00 with the same doctor. Bob's
    request marks her lapsed row expired while it holds the doctor, so locking her row before
    the doctor would deadlock. The helper forces that interleaving."""
    appointment_id = book(alice, clinic, 12)
    act = confirm if act_name == "confirm" else discard
    hold, response = _expired_hold_meets_another_hold_on_the_same_doctor(
        monkeypatch,
        clinic,
        alice,
        bob,
        clock,
        lambda pending_id: act(alice, pending_id),
        stage=lambda: stage_reschedule(alice, clinic, appointment_id, 10),
        lapse_minutes=11,
    )
    assert response.status_code in (200, 409), response.text
    assert appointment(clinic.db, appointment_id).start_at == ist(TOMORROW, 12)


def test_confirming_a_lapsed_cancel_while_another_hold_is_taken_does_not_deadlock(
    monkeypatch, client, clinic, alice, bob, clock
):
    appointment_id = book(alice, clinic, 12)
    hold, response = _expired_hold_meets_another_hold_on_the_same_doctor(
        monkeypatch,
        clinic,
        alice,
        bob,
        clock,
        lambda pending_id: confirm(alice, pending_id),
        stage=lambda: cancel(alice, appointment_id).json(),
        lapse_minutes=11,
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "request_expired"
    assert appointment(clinic.db, appointment_id).status == "confirmed"


# ---- GET /pending-action shows staged changes too ----


def current(patient, headers=None):
    return patient.client.get("/pending-action", headers=headers or patient.headers).json()


def test_the_current_pending_action_shows_a_staged_reschedule_on_any_device(client, clinic, alice):
    appointment_id = book(alice, clinic, 10)
    staged = stage_reschedule(alice, clinic, appointment_id, 11)
    seen = current(alice, alice.device())
    assert seen["id"] == staged["id"]
    assert seen["type"] == "reschedule"
    assert seen["label"] == "Tuesday 3 March 2026, 11:00 IST"
    confirm(alice, staged["id"])
    assert current(alice) is None


def test_the_current_pending_action_shows_a_staged_cancel_on_any_device(client, clinic, alice):
    appointment_id = book(alice, clinic, 10)
    staged = cancel(alice, appointment_id).json()
    seen = current(alice, alice.device())
    assert seen["id"] == staged["id"]
    assert seen["type"] == "cancel"
    assert seen["label"] == "Tuesday 3 March 2026, 10:00 IST"
    discard(alice, staged["id"])
    assert current(alice) is None
