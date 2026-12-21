"""The admin API's real values, checked against the contract the admin pages are built from.

``frontend/e2e/fixtures/admin-contract.json`` holds what the admin pages rely on: the weekdays,
the reasons a branch cannot go live, the shape of branch and shift payloads, and the status and
code of every refusal. The browser tests build their stubbed responses from the same file, so if
the backend changes a value this test fails, and if the file is changed the stubbed pages no
longer match the backend. Names and emails are invented.
"""

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.staffed_hours import WEEKDAYS
from tests.factories import make_account, make_appointment, make_specialty
from tests.staff_helpers import attempt_login, bearer, login, make_staff
from tests.test_admin_config import (
    IST,
    NEW_BRANCH,
    call,
    create_branch,
    create_shift,
    new_clinic,
    ok,
)

CONTRACT = json.loads(
    (Path(__file__).parents[2] / "frontend/e2e/fixtures/admin-contract.json").read_text()
)
REFUSALS = CONTRACT["refusals"]


@pytest.fixture
def admin(client, db, settings, clock):
    user = make_staff(db, settings, role="admin")
    return SimpleNamespace(user=user, headers=bearer(login(client, clock, user)))


@pytest.fixture
def base(db):
    with db.begin() as conn:
        return SimpleNamespace(specialty=make_specialty(conn, "General"))


def detail(response, name):
    expected = REFUSALS[name]
    assert response.status_code == expected["status"], response.text
    body = response.json()["detail"]
    assert body["code"] == name
    if "extra" in expected:
        assert expected["extra"] in body
    return body


def test_the_weekdays_are_the_backends_in_its_order():
    assert CONTRACT["weekdays"] == list(WEEKDAYS)


def test_branch_and_shift_payloads_carry_the_fields_the_pages_read(client, admin):
    branch = create_branch(client, admin)
    shift = create_shift(client, admin)
    assert set(CONTRACT["branchFields"]) <= set(branch)
    assert set(CONTRACT["shiftFields"]) <= set(shift)
    listed = ok(call(client, admin, "GET", "/admin/branches"))["branches"][0]
    assert set(CONTRACT["branchFields"]) <= set(listed)
    assert set(CONTRACT["shiftFields"]) <= set(
        ok(call(client, admin, "GET", "/admin/shifts"))["shifts"][0]
    )


def test_a_branch_that_is_not_ready_reports_exactly_the_contract_reasons(client, admin):
    bare = create_branch(client, admin, name="Bare Branch", staffed_hours=None)
    refused = call(client, admin, "POST", f"/admin/branches/{bare['id']}/activate")
    body = detail(refused, "branch_not_ready")
    assert sorted(body["missing"]) == sorted(CONTRACT["missing"])


def test_a_duplicate_branch_name_is_already_exists(client, admin):
    create_branch(client, admin)
    detail(call(client, admin, "POST", "/admin/branches", NEW_BRANCH), "already_exists")


def test_an_unknown_shift_is_not_found(client, admin):
    detail(call(client, admin, "PATCH", "/admin/shifts/999999", {"name": "Ghost"}), "not_found")


def test_a_shift_in_use_is_refused_with_its_code(client, admin, base):
    clinic = new_clinic(client, admin, base)
    refused = call(
        client, admin, "PATCH", f"/admin/shifts/{clinic.shift['id']}", {"end_time": "15:00"}
    )
    detail(refused, "shift_in_use")


def test_patching_a_shift_to_equal_times_is_invalid_shift(client, admin):
    spare = create_shift(client, admin, "Afternoon", "14:00", "22:00")
    refused = call(client, admin, "PATCH", f"/admin/shifts/{spare['id']}", {"end_time": "14:00"})
    detail(refused, "invalid_shift")


def test_equal_times_on_a_new_shift_or_new_hours_are_validation_errors_with_the_contract_wording(
    client, admin
):
    shift = call(
        client,
        admin,
        "POST",
        "/admin/shifts",
        {"name": "Zero", "start_time": "10:00", "end_time": "10:00"},
    )
    assert shift.status_code == 422
    assert CONTRACT["validation"]["shiftSameTime"] in shift.json()["detail"][0]["msg"]
    hours = {"days": "daily", "from": "08:00", "to": "08:00"}
    branch = call(client, admin, "POST", "/admin/branches", {**NEW_BRANCH, "staffed_hours": hours})
    assert branch.status_code == 422
    assert CONTRACT["validation"]["hoursSameTime"] in branch.json()["detail"][0]["msg"]


def test_a_branch_with_upcoming_appointments_reports_a_count_and_nothing_else(
    client, db, admin, base
):
    clinic = new_clinic(client, admin, base)
    branch_id = clinic.branch["id"]
    ok(call(client, admin, "POST", f"/admin/branches/{branch_id}/activate"))
    with db.begin() as conn:
        account, profile = make_account(conn)
        make_appointment(
            conn,
            account_id=account,
            profile_id=profile,
            start_at=datetime(2026, 3, 3, 4, 0, tzinfo=IST),
            doctor_id=clinic.doctor["id"],
            service_id=clinic.service["id"],
            branch_id=branch_id,
        )
    refused = call(client, admin, "POST", f"/admin/branches/{branch_id}/deactivate")
    body = detail(refused, "has_upcoming_appointments")
    assert body["upcoming_appointments"] == 1
    assert set(body) == {"code", "message", "upcoming_appointments"}


def test_wrong_credentials_are_invalid_credentials(client, clock, db, settings):
    user = make_staff(db, settings, role="admin")
    refused = attempt_login(client, clock, user, password="not the right password at all")
    detail(refused, "invalid_credentials")


def test_an_idle_admin_session_is_session_expired(client, clock, admin):
    assert call(client, admin, "GET", "/admin/branches").status_code == 200
    clock.advance(minutes=120)
    detail(call(client, admin, "GET", "/admin/branches"), "session_expired")
