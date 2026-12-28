# ruff: noqa: F811  (the imported fixtures are used by name as test arguments)
"""The patient's own appointment list, ``GET /appointments`` (issue #229; plan sections 9 and 12).

Same clinic and clock as ``test_bookings``: Monday 2026-03-02 09:00 IST. The exact key set is
checked, so a field that could identify a patient cannot be added without changing a test.
"""

from datetime import timedelta

import pytest

from tests.factories import make_appointment, make_branch
from tests.staff_helpers import bearer, login, make_staff
from tests.test_bookings import (  # noqa: F401  (fixtures)
    TODAY,
    TOMORROW,
    alice,
    bob,
    clinic,
    ist,
    make_patient,
)
from tests.test_reschedule_cancel import (
    appointment,
    book,
    cancel,
    confirm,
    reschedule,
    stage_reschedule,
)

KEYS = {
    "id",
    "status",
    "can_change",
    "branch_id",
    "branch_name",
    "doctor_name",
    "service_id",
    "service_name",
    "start_at",
    "end_at",
    "date",
    "time",
    "label",
}


def listed(patient):
    response = patient.client.get("/appointments", headers=patient.headers)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"appointments"}
    return response.json()["appointments"]


def add(clinic, patient, start_at, **kwargs):
    kwargs.setdefault("branch_id", clinic.branch)
    with clinic.db.begin() as conn:
        return make_appointment(
            conn,
            account_id=patient.account_id,
            profile_id=patient.profile_id,
            start_at=start_at,
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            **kwargs,
        )


def test_a_patient_with_no_appointments_gets_an_empty_list(clinic, alice):
    assert listed(alice) == []


def test_a_row_has_exactly_these_keys_and_values(clinic, alice):
    booked = book(alice, clinic, 10)
    (row,) = listed(alice)
    assert set(row) == KEYS
    assert row == {
        "id": booked,
        "status": "confirmed",
        "can_change": True,
        "branch_id": clinic.branch,
        "branch_name": "Test Branch",
        "doctor_name": "Dr. Test",
        "service_id": clinic.service,
        "service_name": "Test consultation",
        "start_at": "2026-03-03T04:30:00Z",
        "end_at": "2026-03-03T05:00:00Z",
        "date": "2026-03-03",
        "time": "10:00",
        "label": "Tuesday 3 March 2026, 10:00 IST",
    }


def test_every_status_is_listed_in_time_order_and_only_a_future_booking_can_change(clinic, alice):
    past = TODAY - timedelta(days=3)
    late = book(alice, clinic, 11)
    add(clinic, alice, ist(past, 10), status="completed")
    add(clinic, alice, ist(past, 11), status="no_show")
    add(clinic, alice, ist(TOMORROW, 9), status="cancelled")
    started = add(clinic, alice, ist(TODAY, 9))  # starts exactly now
    result = listed(alice)
    assert [r["status"] for r in result] == [
        "completed",
        "no_show",
        "confirmed",
        "cancelled",
        "confirmed",
    ]
    assert [r["id"] for r in result if r["can_change"]] == [late]
    # The flag and the route that makes the change agree.
    assert cancel(alice, started).json()["detail"]["code"] == "not_changeable"


def test_the_date_and_time_are_the_branch_s_own_past_midnight(clinic, alice):
    with clinic.db.begin() as conn:
        dubai = make_branch(conn, "Dubai Branch", "Asia/Dubai")
    # 2026-03-03 00:30 in India is still 2026-03-02 23:00 in Dubai.
    add(clinic, alice, ist(TOMORROW, 0, 30), branch_id=dubai)
    add(clinic, alice, ist(TOMORROW, 1, 30))
    dubai_row, india_row = listed(alice)
    assert (dubai_row["date"], dubai_row["time"]) == ("2026-03-02", "23:00")
    assert (india_row["date"], india_row["time"]) == ("2026-03-03", "01:30")


def test_another_account_s_appointment_is_never_returned_or_changeable(clinic, alice, bob):
    mine = book(alice, clinic, 10)
    theirs = book(bob, clinic, 12)
    assert [r["id"] for r in listed(alice)] == [mine]
    assert [r["id"] for r in listed(bob)] == [theirs]

    before = appointment(clinic.db, theirs)
    token = alice.token_for(clinic, TOMORROW, 13)
    assert cancel(alice, theirs).status_code == 404
    assert reschedule(alice, theirs, token).status_code == 404
    staged = cancel(bob, theirs).json()["id"]
    assert confirm(alice, staged).status_code == 404
    assert appointment(clinic.db, theirs) == before


def test_no_query_parameter_widens_the_list(clinic, alice, bob):
    book(bob, clinic, 12)
    response = alice.client.get(
        "/appointments",
        params={"account_id": bob.account_id, "branch_id": clinic.branch},
        headers=alice.headers,
    )
    assert response.json() == {"appointments": []}


def test_the_list_follows_a_confirmed_reschedule_and_cancel(clinic, alice):
    booked = book(alice, clinic, 10)
    staged = stage_reschedule(alice, clinic, booked, 13)
    assert listed(alice)[0]["time"] == "10:00"  # nothing moves until Confirm
    assert confirm(alice, staged["id"]).status_code == 200
    assert listed(alice)[0]["time"] == "13:00"
    assert confirm(alice, cancel(alice, booked).json()["id"]).status_code == 200
    (row,) = listed(alice)
    assert (row["status"], row["can_change"]) == ("cancelled", False)


@pytest.mark.parametrize("role", ["staff", "admin", "privacy_officer"])
def test_a_portal_role_is_refused(client, db, settings, clock, role):
    session = login(client, clock, make_staff(db, settings, role=role))
    response = client.get("/appointments", headers=bearer(session))
    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "forbidden"


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer not-a-session"}])
def test_no_session_is_refused(client, headers):
    response = client.get("/appointments", headers=headers)
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthenticated"


def test_an_expired_session_is_refused(client, clinic, alice, clock):
    clock.advance(days=60)
    response = client.get("/appointments", headers=alice.headers)
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "session_expired"
