# ruff: noqa: F811  (the imported fixtures are used by name as test arguments)
"""Issues 190 and 208: Confirm re-checks that the doctor, their branch and the service are active
and that the doctor still offers the service.

A hold (or a staged reschedule) reserves a time, but the admin side counts only confirmed
appointments, so an admin can unassign or retire the service, change the doctor's specialty or
deactivate the doctor or the branch while a patient is about to press Confirm. Confirm then
refuses with the usual "no longer available" answer and changes nothing.

Same clinic and clock as ``test_bookings``. The admin changes go through the admin API.
"""

import logging
import time as real_time
from concurrent.futures import ThreadPoolExecutor
from datetime import time
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app import admin_config
from tests.factories import make_branch, make_doctor, make_shift, make_specialty
from tests.staff_helpers import bearer, login, make_staff
from tests.test_admin_config import call, ok
from tests.test_bookings import (  # noqa: F401  (fixtures)
    TOMORROW,
    alice,
    appointments,
    bob,
    clinic,
    make_patient,
    rows,
)
from tests.test_reschedule_cancel import appointment, book, confirm, stage_reschedule

CHANGES = ("unassign", "deactivate", "specialty", "retire_service")


@pytest.fixture
def admin(client, db, settings, clock):
    user = make_staff(db, settings, role="admin")
    return SimpleNamespace(user=user, headers=bearer(login(client, clock, user)))


@pytest.fixture
def other_doctor(clinic):
    """A second doctor for the same service, on the afternoon shift."""
    with clinic.db.begin() as conn:
        specialty = conn.execute(
            text("SELECT specialty_id FROM doctors WHERE id = :d"), {"d": clinic.doctor}
        ).scalar_one()
        afternoon = make_shift(conn, "Afternoon", time(14, 0), time(22, 0))
        return make_doctor(
            conn,
            branch_id=clinic.branch,
            specialty_id=specialty,
            shift_id=afternoon,
            service_ids=[clinic.service],
            name="Dr. Other",
        )


@pytest.fixture
def other_branch(clinic):
    """A second branch whose own doctor offers the same service, on the afternoon shift."""
    with clinic.db.begin() as conn:
        specialty = conn.execute(
            text("SELECT specialty_id FROM doctors WHERE id = :d"), {"d": clinic.doctor}
        ).scalar_one()
        branch = make_branch(conn, "Other Branch")
        doctor = make_doctor(
            conn,
            branch_id=branch,
            specialty_id=specialty,
            shift_id=make_shift(conn, "Afternoon", time(14, 0), time(22, 0)),
            service_ids=[clinic.service],
            name="Dr. Elsewhere",
        )
    return SimpleNamespace(db=clinic.db, branch=branch, service=clinic.service, doctor=doctor)


def deactivate_branch(client, admin, branch_id: int) -> None:
    ok(call(client, admin, "POST", f"/admin/branches/{branch_id}/deactivate"))


def stop_offering(client, admin, clinic, doctor_id: int, change: str) -> None:
    """The doctor stops offering the clinic's service, the way an admin would do it."""
    if change == "retire_service":
        ok(call(client, admin, "PATCH", f"/admin/services/{clinic.service}", {"active": False}))
        return
    url = f"/admin/doctors/{doctor_id}"
    if change == "deactivate":
        ok(call(client, admin, "PATCH", url, {"active": False}))
        return
    ok(call(client, admin, "DELETE", f"{url}/services/{clinic.service}"))
    if change == "specialty":  # allowed only once the old specialty's services are unassigned
        with clinic.db.begin() as conn:
            new = make_specialty(conn, "Dermatology")
        ok(call(client, admin, "PATCH", url, {"specialty_id": new}))


def pending_status(db, pending_id: int) -> str:
    (row,) = rows(db, "SELECT status FROM pending_actions WHERE id = :id", id=pending_id)
    return row.status


def audits(db, action: str):
    return rows(db, "SELECT * FROM audit_log WHERE action = :a", a=action)


@pytest.mark.parametrize("change", CHANGES)
def test_a_hold_is_refused_once_the_doctor_stops_offering_the_service(
    client, clinic, alice, admin, sms, change
):
    hold = alice.hold_at(clinic, 10)
    sent = len(sms.sent)
    stop_offering(client, admin, clinic, clinic.doctor, change)

    response = alice.confirm(hold["id"])
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "slot_taken"
    assert detail["message"] == (
        "Sorry, Tuesday 3 March 2026, 10:00 IST is no longer available and nothing has been "
        "booked. Please choose another time."
    )
    assert detail["hold_again_available"] is False

    assert appointments(clinic.db) == []
    assert pending_status(clinic.db, hold["id"]) == "expired"
    assert audits(clinic.db, "booking.confirmed") == []
    assert rows(clinic.db, "SELECT * FROM notifications") == []
    assert len(sms.sent) == sent

    # Pressing Confirm again gives the same answer.
    again = alice.confirm(hold["id"])
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "slot_taken")
    assert appointments(clinic.db) == []


def test_after_the_refusal_the_patient_can_book_another_time(
    client, clinic, alice, admin, other_doctor
):
    hold = alice.hold_at(clinic, 10)
    stop_offering(client, admin, clinic, clinic.doctor, "unassign")
    assert alice.confirm(hold["id"]).status_code == 409

    another = alice.hold_at(clinic, 15)
    assert another["doctor_id"] == other_doctor
    assert alice.confirm(another["id"]).status_code == 200
    (row,) = appointments(clinic.db)
    assert row.doctor_id == other_doctor


def test_a_hold_with_an_unaffected_doctor_still_confirms(
    client, clinic, alice, admin, other_doctor
):
    hold = alice.hold_at(clinic, 10)
    stop_offering(client, admin, clinic, other_doctor, "unassign")
    response = alice.confirm(hold["id"])
    assert response.status_code == 200, response.text
    assert [row.doctor_id for row in appointments(clinic.db)] == [clinic.doctor]


def test_a_confirmed_booking_still_answers_a_second_press_after_the_doctor_changes(
    client, clinic, alice
):
    """The re-check guards the booking, not the repeat answer about one that exists."""
    hold = alice.hold_at(clinic, 10)
    assert alice.confirm(hold["id"]).status_code == 200
    with clinic.db.begin() as conn:  # the admin API refuses this while the booking stands
        conn.execute(text("DELETE FROM doctor_services WHERE doctor_id = :d"), {"d": clinic.doctor})
    again = alice.confirm(hold["id"])
    assert again.status_code == 200
    assert again.json()["already_confirmed"] is True


@pytest.mark.parametrize("change", CHANGES)
def test_a_staged_reschedule_is_refused_once_the_new_doctor_stops_offering_the_service(
    client, clinic, alice, admin, other_doctor, change
):
    appointment_id = book(alice, clinic, 10)
    before = appointment(clinic.db, appointment_id)
    reminders = rows(clinic.db, "SELECT * FROM notifications ORDER BY id")
    pending = stage_reschedule(alice, clinic, appointment_id, 15)
    assert pending["doctor_id"] == other_doctor
    stop_offering(client, admin, clinic, other_doctor, change)

    response = confirm(alice, pending["id"])
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "request_slot_taken"
    assert detail["message"] == (
        "Sorry, Tuesday 3 March 2026, 15:00 IST is no longer available. Your appointment has not "
        "been changed. Please choose another time."
    )

    assert appointment(clinic.db, appointment_id) == before
    assert rows(clinic.db, "SELECT * FROM notifications ORDER BY id") == reminders
    assert pending_status(clinic.db, pending["id"]) == "expired"
    assert audits(clinic.db, "appointment.rescheduled") == []


def test_a_staged_cancel_does_not_need_the_doctor_to_offer_the_service(client, clinic, alice):
    appointment_id = book(alice, clinic, 10)
    staged = client.post(f"/appointments/{appointment_id}/cancel", headers=alice.headers)
    assert staged.status_code == 201, staged.text
    with clinic.db.begin() as conn:
        conn.execute(text("DELETE FROM doctor_services WHERE doctor_id = :d"), {"d": clinic.doctor})
    assert confirm(alice, staged.json()["id"]).status_code == 200
    assert appointment(clinic.db, appointment_id).status == "cancelled"


def test_a_confirm_that_meets_an_unfinished_unassign_waits_and_is_refused(
    client, clinic, alice, admin, clock
):
    """Both sides lock the doctor, so Confirm sees the admin's change once it commits."""
    hold = alice.hold_at(clinic, 10)
    with ThreadPoolExecutor(1) as pool:
        with clinic.db.begin() as conn:
            admin_config.unassign_doctor_service(
                conn, admin.user.id, clock.now(), clinic.doctor, clinic.service
            )
            pressed = pool.submit(alice.confirm, hold["id"])
            deadline = real_time.monotonic() + 10
            while not rows(clinic.db, "SELECT 1 FROM pg_locks WHERE NOT granted"):
                assert not pressed.done(), "Confirm did not wait for the admin's change"
                assert real_time.monotonic() < deadline, "Confirm never reached the doctor lock"
                real_time.sleep(0.01)
        response = pressed.result(timeout=30)
    assert (response.status_code, response.json()["detail"]["code"]) == (409, "slot_taken")
    assert appointments(clinic.db) == []


def test_a_hold_is_refused_once_the_branch_is_deactivated(
    client, clinic, alice, admin, other_branch, sms
):
    hold = alice.hold_at(clinic, 10)
    sent = len(sms.sent)
    deactivate_branch(client, admin, clinic.branch)

    for _ in range(2):  # pressing Confirm again gives the same answer
        response = alice.confirm(hold["id"])
        assert response.status_code == 409, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "slot_taken"
        assert detail["message"] == (
            "Sorry, Tuesday 3 March 2026, 10:00 IST is no longer available and nothing has been "
            "booked. Please choose another time."
        )
        assert detail["hold_again_available"] is False
        assert appointments(clinic.db) == []

    assert pending_status(clinic.db, hold["id"]) == "expired"
    assert audits(clinic.db, "booking.confirmed") == []
    assert rows(clinic.db, "SELECT * FROM notifications") == []
    assert len(sms.sent) == sent

    # The patient can still book at a branch that is open.
    another = alice.hold_at(other_branch, 15)
    assert alice.confirm(another["id"]).status_code == 200
    assert [row.branch_id for row in appointments(clinic.db)] == [other_branch.branch]


def test_a_hold_still_confirms_when_another_branch_is_deactivated(
    client, clinic, alice, admin, other_branch
):
    hold = alice.hold_at(clinic, 10)
    deactivate_branch(client, admin, other_branch.branch)
    response = alice.confirm(hold["id"])
    assert response.status_code == 200, response.text
    assert [row.branch_id for row in appointments(clinic.db)] == [clinic.branch]


def test_a_staged_reschedule_into_a_deactivated_branch_is_refused(
    client, clinic, alice, admin, other_branch
):
    appointment_id = book(alice, clinic, 10)
    before = appointment(clinic.db, appointment_id)
    reminders = rows(clinic.db, "SELECT * FROM notifications ORDER BY id")
    pending = stage_reschedule(alice, other_branch, appointment_id, 15)
    assert pending["doctor_id"] == other_branch.doctor
    deactivate_branch(client, admin, other_branch.branch)

    response = confirm(alice, pending["id"])
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "request_slot_taken"
    assert detail["message"] == (
        "Sorry, Tuesday 3 March 2026, 15:00 IST is no longer available. Your appointment has not "
        "been changed. Please choose another time."
    )

    assert appointment(clinic.db, appointment_id) == before
    assert rows(clinic.db, "SELECT * FROM notifications ORDER BY id") == reminders
    assert pending_status(clinic.db, pending["id"]) == "expired"
    assert audits(clinic.db, "appointment.rescheduled") == []


def test_a_staged_reschedule_into_an_active_branch_still_applies(
    client, clinic, alice, other_branch
):
    appointment_id = book(alice, clinic, 10)
    pending = stage_reschedule(alice, other_branch, appointment_id, 15)
    response = confirm(alice, pending["id"])
    assert response.status_code == 200, response.text
    moved = appointment(clinic.db, appointment_id)
    assert (moved.branch_id, moved.doctor_id) == (other_branch.branch, other_branch.doctor)


def test_a_confirm_that_meets_an_unfinished_branch_deactivation_waits_and_is_refused(
    client, clinic, alice, admin, clock
):
    """Both sides lock the branch, so Confirm sees the deactivation once it commits."""
    hold = alice.hold_at(clinic, 10)
    with ThreadPoolExecutor(1) as pool:
        with clinic.db.begin() as conn:
            admin_config.deactivate_branch(conn, admin.user.id, clock.now(), clinic.branch)
            pressed = pool.submit(alice.confirm, hold["id"])
            deadline = real_time.monotonic() + 10
            while not rows(clinic.db, "SELECT 1 FROM pg_locks WHERE NOT granted"):
                assert not pressed.done(), "Confirm did not wait for the deactivation"
                assert real_time.monotonic() < deadline, "Confirm never reached the branch lock"
                real_time.sleep(0.01)
        response = pressed.result(timeout=30)
    assert (response.status_code, response.json()["detail"]["code"]) == (409, "slot_taken")
    assert appointments(clinic.db) == []


def test_the_refusals_put_no_patient_text_or_identity_in_the_logs(
    client, clinic, alice, bob, admin, other_doctor, caplog
):
    names = ("Zzqx Alicetest", "Zzqx Bobtest")
    with clinic.db.begin() as conn:
        for patient, name in zip((alice, bob), names, strict=True):
            conn.execute(
                text("UPDATE patient_profiles SET name = :n WHERE id = :p"),
                {"n": name, "p": patient.profile_id},
            )
    appointment_id = book(bob, clinic, 11)
    pending = stage_reschedule(bob, clinic, appointment_id, 15)
    hold = alice.hold_at(clinic, 16)
    stop_offering(client, admin, clinic, other_doctor, "unassign")

    caplog.set_level(logging.DEBUG)
    refusals = [alice.confirm(hold["id"]), confirm(bob, pending["id"])]
    assert [r.status_code for r in refusals] == [409, 409]

    phones = [r.phone for r in rows(clinic.db, "SELECT phone FROM patient_accounts")]
    tokens = [p.headers["Authorization"].removeprefix("Bearer ") for p in (alice, bob)]
    messages = [r.json()["detail"]["message"] for r in refusals]
    leaked = [
        kind
        for kind, values in (
            ("name", names),
            ("phone", phones),
            ("token", tokens),
            ("message", messages),
        )
        if any(value in caplog.text for value in values)
    ]
    assert leaked == []  # names the kind only, so a failure prints no value
