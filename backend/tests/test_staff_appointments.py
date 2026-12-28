"""The staff appointments list for the unified app (issue #231; STF-05, STF-08, STF-09, STF-22).

The rows hold no patient identity, and the exact key set is checked, so a field that could
identify a patient cannot be added without changing a test. The clock starts at 2026-03-02 09:00
in India, a Monday.
"""

from datetime import datetime, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from tests.auth_helpers import bearer as patient_bearer
from tests.auth_helpers import login as patient_login
from tests.auth_helpers import phone
from tests.factories import (
    make_account,
    make_appointment,
    make_branch,
    make_doctor,
    make_service,
    make_shift,
    make_specialty,
)
from tests.staff_helpers import bearer, login, make_staff

IST = ZoneInfo("Asia/Kolkata")
PATH = "/staff/appointments"
BODY_KEYS = {"date_from", "date_to", "appointments"}
ROW_KEYS = {
    "appointment_id",
    "doctor_id",
    "doctor_name",
    "service_id",
    "service_name",
    "date",
    "start_at",
    "end_at",
    "label",
    "status",
}


@pytest.fixture
def world(db, settings):
    """Branch A with two night doctors (22:00 to 06:00), and branch B with one."""
    with db.begin() as conn:
        spec = make_specialty(conn)
        service = make_service(conn, spec)
        shift = make_shift(conn, "Night", time(22, 0), time(6, 0))
        common = {"specialty_id": spec, "shift_id": shift, "service_ids": [service]}
        a = make_branch(conn, "Branch A")
        b = make_branch(conn, "Branch B")
        one = make_doctor(conn, branch_id=a, name="Dr. One", **common)
        two = make_doctor(conn, branch_id=a, name="Dr. Two", **common)
        other = make_doctor(conn, branch_id=b, name="Dr. Other", **common)
        account, profile = make_account(conn)
    return SimpleNamespace(
        db=db,
        a=a,
        b=b,
        one=one,
        two=two,
        other=other,
        branch_of={one: a, two: a, other: b},
        service=service,
        who={"account_id": account, "profile_id": profile},
        staff=make_staff(db, settings, branch_id=a),
    )


@pytest.fixture
def ask(client, clock, world):
    """Read the list as branch A's staff member, with the given filters."""
    headers = bearer(login(client, clock, world.staff))

    def read(**params):
        return client.get(PATH, params=params, headers=headers)

    return read


def ist(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 3, day, hour, minute, tzinfo=IST)


def visit(world, doctor: int, start_at: datetime, status: str = "confirmed") -> int:
    with world.db.begin() as conn:
        return make_appointment(
            conn,
            start_at=start_at,
            status=status,
            branch_id=world.branch_of[doctor],
            doctor_id=doctor,
            service_id=world.service,
            **world.who,
        )


def ids(response) -> list[int]:
    assert response.status_code == 200, response.text
    return [row["appointment_id"] for row in response.json()["appointments"]]


# STF-09: the exact keys, with the values the staff calendar gives for the same appointment.
def test_the_response_keys_are_an_exact_fixed_set(client, clock, world):
    appointment = visit(world, world.one, ist(2, 23))
    headers = bearer(login(client, clock, world.staff))
    body = client.get(PATH, headers=headers).json()
    assert set(body) == BODY_KEYS
    (row,) = body["appointments"]
    assert set(row) == ROW_KEYS
    calendar = client.get(
        "/staff/calendar",
        params={"date_from": "2026-03-02", "date_to": "2026-03-02"},
        headers=headers,
    ).json()["appointments"][0]
    assert row == {key: calendar[key] for key in ROW_KEYS - {"date"}} | {"date": "2026-03-02"}
    assert (row["appointment_id"], row["status"]) == (appointment, "confirmed")


# STF-05, STF-08: the wrong role is refused, and so is everyone without a portal session.
@pytest.mark.parametrize("role", ["admin", "privacy_officer"])
def test_the_wrong_role_is_refused(client, db, settings, clock, role):
    headers = bearer(login(client, clock, make_staff(db, settings, role=role)))
    assert client.get(PATH, headers=headers).status_code == 403


def test_no_portal_session_is_unauthorised(client, sms):
    assert client.get(PATH).status_code == 401
    patient = patient_bearer(patient_login(client, sms, phone(231)))
    assert client.get(PATH, headers=patient).status_code == 401


# STF-22: one branch per account; no filter reaches another branch.
def test_staff_see_only_their_own_branch(client, world, ask):
    own = visit(world, world.one, ist(2, 23))
    visit(world, world.other, ist(2, 23))
    assert ids(ask()) == [own]
    assert ids(ask(branch_id=world.b)) == [own]
    assert ids(ask(doctor_id=world.other)) == []
    operation = client.app.openapi()["paths"][PATH]["get"]
    names = {parameter["name"] for parameter in operation["parameters"]}
    assert names == {"date_from", "date_to", "doctor_id", "status"}


def test_filters_by_doctor_and_status_combine(world, ask):
    done = visit(world, world.one, ist(2, 1), "completed")
    upcoming = visit(world, world.one, ist(2, 23))
    cancelled = visit(world, world.two, ist(3, 0), "cancelled")
    missed = visit(world, world.two, ist(2, 2), "no_show")
    assert ids(ask()) == [done, missed, upcoming, cancelled]
    assert ids(ask(doctor_id=world.one)) == [done, upcoming]
    for status, expected in {
        "completed": done,
        "confirmed": upcoming,
        "cancelled": cancelled,
        "no_show": missed,
    }.items():
        assert ids(ask(status=status)) == [expected]
    assert ids(ask(doctor_id=world.two, status="no_show")) == [missed]
    assert ids(ask(doctor_id=world.two, status="completed")) == []


# The night shift crosses midnight: each visit belongs to the branch-local day it starts on.
def test_dates_follow_the_branch_day_across_midnight(world, ask):
    before = visit(world, world.two, ist(3, 23, 45))  # ends on 4 March
    after = visit(world, world.one, ist(4, 0, 0))
    early = visit(world, world.one, ist(4, 5, 15))  # still 3 March in UTC
    third = ask(date_from="2026-03-03", date_to="2026-03-03")
    fourth = ask(date_from="2026-03-04", date_to="2026-03-04")
    assert ids(third) == [before]
    assert ids(fourth) == [after, early]
    assert {row["date"] for row in fourth.json()["appointments"]} == {"2026-03-04"}
    assert "4 March 2026" in fourth.json()["appointments"][0]["label"]


# The default range is the branch's own today and the six days after it, on the server's clock.
def test_without_dates_the_week_starts_on_the_branch_day(client, clock, world):
    today = visit(world, world.one, ist(3, 0, 0))
    last = visit(world, world.one, ist(9, 23, 30))
    visit(world, world.two, ist(2, 23, 45))
    visit(world, world.one, ist(10, 0, 0))
    clock.advance(hours=15, minutes=10)  # 00:10 on 3 March in India, still 2 March in UTC
    headers = bearer(login(client, clock, world.staff))
    response = client.get(PATH, headers=headers)
    assert ids(response) == [today, last]
    body = response.json()
    assert (body["date_from"], body["date_to"]) == ("2026-03-03", "2026-03-09")


def test_one_date_alone_gives_the_week_from_or_up_to_it(ask):
    body = ask(date_from="2026-03-20").json()
    assert (body["date_from"], body["date_to"]) == ("2026-03-20", "2026-03-26")
    body = ask(date_to="2026-03-20").json()
    assert (body["date_from"], body["date_to"]) == ("2026-03-14", "2026-03-20")


def test_a_whole_month_is_allowed_and_a_wrong_range_is_refused(ask):
    assert ask(date_from="2026-03-01", date_to="2026-03-31").status_code == 200
    for start, end in [
        ("2026-03-05", "2026-03-04"),
        ("2026-03-01", "2026-04-02"),
        ("9999-12-31", "9999-12-31"),
    ]:
        refused = ask(date_from=start, date_to=end)
        assert refused.status_code == 422
        assert refused.json()["detail"]["code"] == "invalid_range"
    assert ask(date_from="9999-12-31").json()["detail"]["code"] == "invalid_range"
    assert ask(status="lost").status_code == 422
