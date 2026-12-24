"""The admin API's real values, checked against the contract the admin pages are built from.

``frontend/e2e/fixtures/admin-contract.json`` holds what the admin pages rely on: the weekdays,
the reasons a branch cannot go live, the shape of branch, shift, service, doctor and policy
payloads, the form of a price, the wording of a refused policy value, and the status and code of
every refusal. The browser tests build their stubbed responses from the same file, so if
the backend changes a value this test fails, and if the file is changed the stubbed pages no
longer match the backend. Names and emails are invented.
"""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.admin_config import AdminError, update_user
from app.audit import ADMIN_VISIBLE_ACTIONS
from app.handoffs import REASON_CODES
from app.monitoring import ALERT_CODES
from app.staffed_hours import WEEKDAYS
from tests.factories import make_account, make_appointment, make_specialty
from tests.staff_helpers import attempt_login, bearer, fail_logins, login, make_staff
from tests.test_admin_config import (
    IST,
    NEW_BRANCH,
    call,
    create_branch,
    create_doctor,
    create_service,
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


# ---- services, doctors, prices and policies (#171, PR B) ----


def fields(payload, name):
    """The payload has exactly the contract's fields: the stub builds its rows from that list."""
    assert sorted(payload) == sorted(CONTRACT[name])


def test_service_payloads_carry_exactly_the_contract_fields(client, admin, base):
    created = create_service(client, admin, base)
    fields(created, "serviceFields")
    fields(ok(call(client, admin, "GET", "/admin/services"))["services"][0], "serviceFields")
    path = f"/admin/services/{created['id']}"
    fields(ok(call(client, admin, "PATCH", path, {"price": "650"})), "serviceFields")


def test_a_price_comes_back_as_the_contract_money_form(client, admin, base):
    created = create_service(client, admin, base, price="500")
    assert re.fullmatch(CONTRACT["money"], created["price"])
    assert created["price"] == "500.00"
    changed = ok(call(client, admin, "PATCH", f"/admin/services/{created['id']}", {"price": "7.5"}))
    assert changed["price"] == "7.50"


def test_doctor_list_and_details_carry_exactly_the_contract_fields(client, admin, base):
    clinic = new_clinic(client, admin, base)
    fields(clinic.doctor, "doctorFields")
    fields(ok(call(client, admin, "GET", "/admin/doctors"))["doctors"][0], "doctorFields")
    details = ok(call(client, admin, "GET", f"/admin/doctors/{clinic.doctor['id']}"))
    fields(details, "doctorDetailFields")
    fields(details["working_hours"][0], "workingHourFields")
    fields(details["services"][0], "doctorServiceFields")
    patched = ok(
        call(client, admin, "PATCH", f"/admin/doctors/{clinic.doctor['id']}", {"bio": "Sample"})
    )
    fields(patched, "doctorFields")


def test_working_hours_number_the_weekdays_from_the_first_contract_weekday(client, admin, base):
    branch = create_branch(client, admin)
    shift = create_shift(client, admin)
    service = create_service(client, admin, base)
    doctor = create_doctor(client, admin, base, branch, shift, [service], weekdays=[0, 6])
    details = ok(call(client, admin, "GET", f"/admin/doctors/{doctor['id']}"))
    assert [h["weekday"] for h in details["working_hours"]] == [0, 6]
    assert len(CONTRACT["weekdays"]) == 7  # 0 is weekdays[0] ("mon"), 6 is weekdays[6] ("sun")
    assert (details["working_hours"][0]["start_time"], details["working_hours"][0]["end_time"]) == (
        shift["start_time"],
        shift["end_time"],
    )


def test_override_and_unassign_answers_carry_exactly_the_contract_fields(client, admin, base):
    clinic = new_clinic(client, admin, base)
    path = f"/admin/doctors/{clinic.doctor['id']}/services/{clinic.service['id']}"
    set_ = ok(call(client, admin, "PUT", path, {"price_override": "900"}))
    fields(set_, "overrideFields")
    assert set_["price_override"] == "900.00"
    cleared = ok(call(client, admin, "PUT", path, {"price_override": None}))
    assert cleared["price_override"] is None
    removed = ok(call(client, admin, "DELETE", path))
    fields(removed, "unassignFields")
    assert removed["assigned"] is False


def test_unassigning_a_booked_service_reports_a_count_and_nothing_else(client, db, admin, base):
    clinic = new_clinic(client, admin, base)
    with db.begin() as conn:
        account, profile = make_account(conn)
        make_appointment(
            conn,
            account_id=account,
            profile_id=profile,
            start_at=datetime(2026, 3, 3, 4, 0, tzinfo=IST),
            doctor_id=clinic.doctor["id"],
            service_id=clinic.service["id"],
            branch_id=clinic.branch["id"],
        )
    path = f"/admin/doctors/{clinic.doctor['id']}/services/{clinic.service['id']}"
    body = detail(call(client, admin, "DELETE", path), "has_upcoming_appointments")
    assert set(body) == {"code", "message", "upcoming_appointments"}
    detail(
        call(client, admin, "DELETE", f"/admin/doctors/{clinic.doctor['id']}/services/999999"),
        "not_found",
    )


def test_a_specialty_change_is_refused_with_its_codes(client, db, admin, base):
    clinic = new_clinic(client, admin, base)
    with db.begin() as conn:
        other = make_specialty(conn, "Dermatology")
        account, profile = make_account(conn)
        make_appointment(
            conn,
            account_id=account,
            profile_id=profile,
            start_at=datetime(2026, 3, 3, 4, 0, tzinfo=IST),
            doctor_id=clinic.doctor["id"],
            service_id=clinic.service["id"],
            branch_id=clinic.branch["id"],
        )
    path = f"/admin/doctors/{clinic.doctor['id']}"
    detail(call(client, admin, "PATCH", path, {"specialty_id": 999999}), "not_found")
    booked = call(client, admin, "PATCH", path, {"specialty_id": other})
    body = detail(booked, "has_upcoming_appointments")
    assert set(body) == {"code", "message", "upcoming_appointments"}
    with db.begin() as conn:
        conn.execute(text("UPDATE appointments SET status = 'cancelled'"))
    assigned = call(client, admin, "PATCH", path, {"specialty_id": other})
    body = detail(assigned, "specialty_services_assigned")
    assert set(body) == {"code", "message", "services"}
    assert [sorted(row) for row in body["services"]] == [sorted(CONTRACT["specialtyServiceFields"])]


def test_a_service_too_long_for_a_day_is_invalid_service(client, admin, base):
    created = create_service(client, admin, base)
    path = f"/admin/services/{created['id']}"
    detail(
        call(client, admin, "PATCH", path, {"duration_min": 1000, "buffer_min": 500}),
        "invalid_service",
    )


def test_offering_a_service_that_is_off_sale_is_service_inactive(client, admin, base):
    clinic = new_clinic(client, admin, base)
    ok(call(client, admin, "PATCH", f"/admin/services/{clinic.service['id']}", {"active": False}))
    path = f"/admin/doctors/{clinic.doctor['id']}/services/{clinic.service['id']}"
    detail(call(client, admin, "PUT", path, {"price_override": "900.00"}), "service_inactive")


def test_bad_prices_are_validation_errors_located_at_the_price_field(client, admin, base):
    clinic = new_clinic(client, admin, base)
    refused = call(
        client, admin, "PATCH", f"/admin/services/{clinic.service['id']}", {"price": "-1"}
    )
    assert refused.status_code == 422
    assert refused.json()["detail"][0]["loc"][-1] == "price"
    path = f"/admin/doctors/{clinic.doctor['id']}/services/{clinic.service['id']}"
    refused = call(client, admin, "PUT", path, {"price_override": "1.234"})
    assert refused.status_code == 422
    assert refused.json()["detail"][0]["loc"][-1] == "price_override"


def test_policy_payloads_carry_exactly_the_contract_fields(client, admin):
    listed = ok(call(client, admin, "GET", "/admin/policies"))["policies"]
    for policy in listed:
        fields(policy, "policyFields")
    fields(
        ok(call(client, admin, "PUT", "/admin/policies/max_reschedules", {"value": 3})),
        "policyFields",
    )


@pytest.mark.parametrize("value", ["ninety", 2.5, 0, 10_001, None, True])
def test_a_refused_policy_value_names_its_limits_in_the_contract_form(client, admin, value):
    from app.admin_config import MAX_POLICY_INT, POLICY_RULES

    body = detail(
        call(client, admin, "PUT", "/admin/policies/booking_window_days", {"value": value}),
        "invalid_policy",
    )
    minimum = POLICY_RULES["booking_window_days"][1]
    expected = CONTRACT["policyMessages"]["range"].format(
        key="booking_window_days", min=minimum, max=MAX_POLICY_INT
    )
    assert body["message"] == expected


def test_a_value_on_a_text_policy_is_refused_in_the_contract_form(client, admin):
    key = "visiting_rules"
    ok(call(client, admin, "PUT", f"/admin/policies/{key}", {"title": "Visiting", "body": "Text"}))
    body = detail(
        call(client, admin, "PUT", f"/admin/policies/{key}", {"value": 3}), "invalid_policy"
    )
    assert body["message"] == CONTRACT["policyMessages"]["textOnly"].format(key=key)


# ---- retention periods (#175) ----


def test_retention_payloads_carry_exactly_the_contract_fields(client, admin):
    listed = ok(call(client, admin, "GET", "/admin/retention"))["retention"]
    assert all(set(row) == set(CONTRACT["retentionFields"]) for row in listed)
    seeded = [(row["data_class"], row["keep_days"]) for row in listed]
    assert seeded == list(CONTRACT["retentionClasses"].items())
    fixed = [row["data_class"] for row in listed if row["editable"] is False]
    assert fixed == CONTRACT["retentionNotEditable"]
    assert all(row["editable"] is True for row in listed if row["data_class"] not in fixed)
    path = "/admin/retention/chat_transcript"
    for days, shortened in ((120, False), (30, True)):
        changed = ok(call(client, admin, "PUT", path, {"keep_days": days}))
        assert set(changed) == set(CONTRACT["retentionChangeFields"])
        assert changed["shortened"] is shortened


def test_an_unknown_data_class_is_not_found(client, admin):
    refused = call(client, admin, "PUT", "/admin/retention/no_such_class", {"keep_days": 30})
    detail(refused, "not_found")


def test_a_period_for_memory_facts_is_kept_until_deleted(client, admin):
    refused = call(client, admin, "PUT", "/admin/retention/memory_fact", {"keep_days": 30})
    detail(refused, "kept_until_deleted")


def test_a_period_for_a_class_with_no_purger_is_retention_not_enforced(client, db, admin):
    with db.begin() as conn:
        conn.execute(
            text("INSERT INTO retention (data_class, keep_days) VALUES ('future_class', 9)")
        )
    listed = ok(call(client, admin, "GET", "/admin/retention"))["retention"]
    assert listed[-1] == {"data_class": "future_class", "keep_days": 9, "editable": False}
    refused = call(client, admin, "PUT", "/admin/retention/future_class", {"keep_days": 30})
    detail(refused, "retention_not_enforced")


def test_handoff_text_kept_longer_than_its_ticket_is_refused_with_its_code(client, admin):
    refused = call(client, admin, "PUT", "/admin/retention/handoff_text", {"keep_days": 1500})
    detail(refused, "handoff_text_outlives_metadata")


@pytest.mark.parametrize(("keep_days", "bound"), [(0, "ge"), (3651, "le")])
def test_a_period_out_of_range_names_the_contract_limits(client, admin, keep_days, bound):
    body = {"keep_days": keep_days}
    refused = call(client, admin, "PUT", "/admin/retention/chat_transcript", body)
    entry = refused_field(refused, "keep_days")
    assert limit_in(entry) == CONTRACT["limits"]["keep_days"][bound]


# ---- adding a service or a doctor (#171; specialties listed by issue #180, merged in #183) ----


def refused_field(response, field):
    """The first 422 entry, which must be located at ``field``."""
    assert response.status_code == 422, response.text
    entry = response.json()["detail"][0]
    assert entry["loc"][-1] == field
    return entry


def limit_in(entry):
    """The limit a refusal names, read with the ctx key the contract gives for its type."""
    return entry["ctx"][CONTRACT["validationTypes"][entry["type"]]]


def test_specialties_carry_exactly_the_contract_fields(client, admin, base, db):
    with db.begin() as conn:
        make_specialty(conn, "Cardiology")
    listed = ok(call(client, admin, "GET", "/admin/specialties"))["specialties"]
    assert [s["name"] for s in listed] == ["Cardiology", "General"]  # in name order
    for specialty in listed:
        fields(specialty, "specialtyFields")


def test_the_audit_log_carries_exactly_the_contract_fields(client, admin):
    create_branch(client, admin)
    page = ok(call(client, admin, "GET", "/admin/audit?limit=1"))
    fields(page, "auditPageFields")
    (entry,) = page["entries"]
    fields(entry, "auditFields")
    assert entry["action"] == "admin.branch.create"  # newest first: after the login
    assert isinstance(page["next_before"], int)
    last = ok(call(client, admin, "GET", f"/admin/audit?before={page['next_before']}"))
    fields(last, "auditPageFields")
    assert last["next_before"] is None


def test_the_audit_actions_are_the_ones_an_admin_may_read():
    assert CONTRACT["auditActions"] == list(ADMIN_VISIBLE_ACTIONS)


def test_a_shift_change_is_audited_with_the_shift_before_and_after(client, admin, base):
    clinic = new_clinic(client, admin, base)
    night = create_shift(client, admin, "Overnight", "22:00", "06:00")
    url = f"/admin/doctors/{clinic.doctor['id']}"
    changed = ok(call(client, admin, "PATCH", url, {"shift_id": night["id"]}))
    fields(changed, "doctorFields")  # no hours: the page reads the details again for them
    hours = ok(call(client, admin, "GET", url))["working_hours"]
    assert {(h["start_time"], h["end_time"]) for h in hours} == {("22:00", "06:00")}
    page = ok(call(client, admin, "GET", "/admin/audit?action=admin.doctor.update"))
    (entry,) = page["entries"]
    assert entry["entity"] == "doctor"
    assert entry["before"] == {"shift_id": clinic.shift["id"]}
    assert entry["after"] == {"shift_id": night["id"]}


def test_a_shift_change_with_an_appointment_outside_it_lists_the_conflicts(client, admin, base, db):
    clinic = new_clinic(client, admin, base)
    night = create_shift(client, admin, "Overnight", "22:00", "06:00")
    with db.begin() as conn:
        account_id, profile_id = make_account(conn)
        make_appointment(
            conn,
            account_id=account_id,
            profile_id=profile_id,
            doctor_id=clinic.doctor["id"],
            service_id=clinic.service["id"],
            branch_id=clinic.branch["id"],
            start_at=datetime(2026, 3, 9, 10, 0, tzinfo=IST),
        )
    refused = call(
        client,
        admin,
        "PATCH",
        f"/admin/doctors/{clinic.doctor['id']}",
        {"shift_id": night["id"]},
    )
    (conflict,) = detail(refused, "appointment_conflicts")["conflicts"]
    fields(conflict, "conflictFields")


def test_a_shift_change_to_an_unknown_shift_is_not_found(client, admin, base):
    clinic = new_clinic(client, admin, base)
    url = f"/admin/doctors/{clinic.doctor['id']}"
    detail(call(client, admin, "PATCH", url, {"shift_id": 999999}), "not_found")


def test_the_reports_carry_exactly_the_contract_fields(client, admin, base):
    branch = new_clinic(client, admin, base).branch
    report = ok(call(client, admin, "GET", "/admin/reports?start=2026-03-01&end=2026-03-31"))
    fields(report, "reportFields")
    (row,) = report["branches"]
    assert sorted(row) == sorted(CONTRACT["reportBranchKeys"] + CONTRACT["reportBlockFields"])
    assert row["branch_id"] == branch["id"]
    fields(report["overall"], "reportBlockFields")
    for block in (row, report["overall"]):
        for part, names in CONTRACT["reportPartFields"].items():
            assert sorted(block[part]) == sorted(names), part
        assert sorted(block["anonymous_urgent"]["by_stage"]) == sorted(
            CONTRACT["anonymousUrgentStages"]
        )
    # Events with no known branch: the same shape, or null when one branch was asked for.
    assert report["anonymous_urgent_no_branch"] == report["overall"]["anonymous_urgent"]
    assert row["no_show_rate"] is None  # nothing booked, so nothing to divide by
    one = ok(
        call(
            client,
            admin,
            "GET",
            f"/admin/reports?start=2026-03-01&end=2026-03-31&branch_id={branch['id']}",
        )
    )
    assert [b["branch_id"] for b in one["branches"]] == [branch["id"]]
    fields(one, "reportFields")
    assert one["anonymous_urgent_no_branch"] is None


def test_the_longest_report_period_is_the_contracts(client, admin):
    start = datetime(2025, 1, 1).date()
    last = start + timedelta(days=CONTRACT["reportMaxDays"])
    ok(call(client, admin, "GET", f"/admin/reports?start={start}&end={last}"))
    for end in (last + timedelta(days=1), start):
        refused = call(client, admin, "GET", f"/admin/reports?start={start}&end={end}")
        assert refused.status_code == 422


def test_the_handoff_reasons_and_alert_codes_are_the_backends():
    assert CONTRACT["handoffReasons"] == list(REASON_CODES)
    assert sorted(CONTRACT["alertCodes"]) == sorted(ALERT_CODES)


def test_monitoring_carries_the_contract_fields_and_counts(client, admin):
    monitor = client.app.state.monitor
    monitor.alert("handoff_spike", count=3)
    snapshot = ok(call(client, admin, "GET", "/admin/monitoring"))
    fields(snapshot, "monitoringFields")
    alert = snapshot["recent_alerts"][-1]
    assert set(CONTRACT["recentAlertFields"]) <= set(alert)
    assert alert["code"] == "handoff_spike"


def test_a_created_service_and_doctor_carry_the_contract_fields_and_start_active(
    client, admin, base
):
    service = create_service(client, admin, base, price="650")
    fields(service, "serviceFields")
    assert service["active"] is CONTRACT["createdActive"]
    assert service["price"] == "650.00"
    branch = create_branch(client, admin)
    shift = create_shift(client, admin)
    doctor = create_doctor(client, admin, base, branch, shift, [service])
    fields(doctor, "doctorFields")
    assert doctor["active"] is CONTRACT["createdActive"]


@pytest.mark.parametrize("field", ["name", "appointment_type", "prep_instructions"])
def test_a_too_long_service_field_names_the_contract_limit(client, admin, base, field):
    too_long = "x" * (CONTRACT["limits"][field]["max_length"] + 1)
    refused = call(
        client,
        admin,
        "POST",
        "/admin/services",
        {
            "name": "Sample",
            "specialty_id": base.specialty,
            "appointment_type": "consultation",
            "duration_min": 30,
            "price": "500",
            field: too_long,
        },
    )
    entry = refused_field(refused, field)
    assert entry["type"] == "string_too_long"
    assert limit_in(entry) == CONTRACT["limits"][field]["max_length"]


@pytest.mark.parametrize(
    ("field", "value", "kind", "bound"),
    [
        ("duration_min", 0, "greater_than", "gt"),
        ("duration_min", 1441, "less_than_equal", "le"),
        ("buffer_min", -1, "greater_than_equal", "ge"),
        ("buffer_min", 1441, "less_than_equal", "le"),
    ],
)
def test_minutes_out_of_range_name_the_contract_limits(
    client, admin, base, field, value, kind, bound
):
    body = {
        "name": "Sample",
        "specialty_id": base.specialty,
        "appointment_type": "consultation",
        "duration_min": 30,
        "price": "500",
        field: value,
    }
    entry = refused_field(call(client, admin, "POST", "/admin/services", body), field)
    assert entry["type"] == kind
    assert limit_in(entry) == CONTRACT["limits"][field][bound]


def test_an_empty_service_name_is_string_too_short(client, admin, base):
    body = {
        "name": "   ",
        "specialty_id": base.specialty,
        "appointment_type": "consultation",
        "duration_min": 30,
        "price": "500",
    }
    entry = refused_field(call(client, admin, "POST", "/admin/services", body), "name")
    assert entry["type"] == "string_too_short"
    assert limit_in(entry) == CONTRACT["limits"]["name"]["min_length"]


def test_a_created_service_too_long_for_a_day_is_invalid_service(client, admin, base):
    detail(
        call(
            client,
            admin,
            "POST",
            "/admin/services",
            {
                "name": "Sample",
                "specialty_id": base.specialty,
                "appointment_type": "consultation",
                "duration_min": 1000,
                "buffer_min": 500,
                "price": "500",
            },
        ),
        "invalid_service",
    )


def test_an_unknown_specialty_branch_or_shift_on_a_create_is_not_found(client, admin, base):
    service = {
        "name": "Sample",
        "specialty_id": 999999,
        "appointment_type": "consultation",
        "duration_min": 30,
        "price": "500",
    }
    detail(call(client, admin, "POST", "/admin/services", service), "not_found")
    branch = create_branch(client, admin)
    shift = create_shift(client, admin)
    doctor = {
        "branch_id": branch["id"],
        "specialty_id": base.specialty,
        "shift_id": shift["id"],
        "display_name": "Dr. Sample",
    }
    for key in ("branch_id", "specialty_id", "shift_id"):
        missing = {**doctor, key: 999999}
        detail(call(client, admin, "POST", "/admin/doctors", missing), "not_found")


@pytest.mark.parametrize("field", ["display_name", "bio"])
def test_a_too_long_doctor_field_names_the_contract_limit(client, admin, base, field):
    branch = create_branch(client, admin)
    shift = create_shift(client, admin)
    body = {
        "branch_id": branch["id"],
        "specialty_id": base.specialty,
        "shift_id": shift["id"],
        "display_name": "Dr. Sample",
        field: "x" * (CONTRACT["limits"][field]["max_length"] + 1),
    }
    entry = refused_field(call(client, admin, "POST", "/admin/doctors", body), field)
    assert entry["type"] == "string_too_long"
    assert limit_in(entry) == CONTRACT["limits"][field]["max_length"]


def test_an_empty_appointment_type_names_the_contract_min_length(client, admin, base):
    body = {
        "name": "Sample",
        "specialty_id": base.specialty,
        "appointment_type": "   ",
        "duration_min": 30,
        "price": "500",
    }
    entry = refused_field(call(client, admin, "POST", "/admin/services", body), "appointment_type")
    assert entry["type"] == "string_too_short"
    assert limit_in(entry) == CONTRACT["limits"]["appointment_type"]["min_length"]


def test_an_empty_doctor_name_names_the_contract_min_length(client, admin, base):
    branch = create_branch(client, admin)
    shift = create_shift(client, admin)
    body = {
        "branch_id": branch["id"],
        "specialty_id": base.specialty,
        "shift_id": shift["id"],
        "display_name": "   ",
    }
    entry = refused_field(call(client, admin, "POST", "/admin/doctors", body), "display_name")
    assert entry["type"] == "string_too_short"
    assert limit_in(entry) == CONTRACT["limits"]["display_name"]["min_length"]


def test_a_doctor_with_no_working_day_is_too_short_at_weekdays(client, admin, base):
    branch = create_branch(client, admin)
    shift = create_shift(client, admin)
    body = {
        "branch_id": branch["id"],
        "specialty_id": base.specialty,
        "shift_id": shift["id"],
        "display_name": "Dr. Sample",
        "weekdays": [],
    }
    entry = refused_field(call(client, admin, "POST", "/admin/doctors", body), "weekdays")
    assert entry["type"] == "too_short"
    assert limit_in(entry) == CONTRACT["limits"]["weekdays"]["min_length"]


def test_a_new_doctor_offering_a_service_off_sale_is_service_inactive(client, admin, base):
    branch = create_branch(client, admin)
    shift = create_shift(client, admin)
    service = create_service(client, admin, base)
    ok(call(client, admin, "PATCH", f"/admin/services/{service['id']}", {"active": False}))
    refused = call(
        client,
        admin,
        "POST",
        "/admin/doctors",
        {
            "branch_id": branch["id"],
            "specialty_id": base.specialty,
            "shift_id": shift["id"],
            "display_name": "Dr. Sample",
            "service_ids": [service["id"]],
        },
    )
    detail(refused, "service_inactive")


# ---- users, unlock and alerts (#171, PR C) ----
#
# A created user's answer holds a TOTP secret, and a refused create echoes what was sent. Nothing
# below prints a response body: assertions compare the status, key names, types and booleans only.

NEW_USER_PASSWORD = "a long synthetic passphrase"


def new_user(client, admin, **changes):
    body = {"role": "admin", "email": "new.user@example.invalid", "password": NEW_USER_PASSWORD}
    return call(client, admin, "POST", "/admin/users", {**body, **changes})


def refused_user(response, field):
    """The type and limit of a refused create, without the value the refusal echoes."""
    status = response.status_code
    assert status == 422
    entry = response.json()["detail"][0]
    where = entry["loc"][-1]
    assert where == field
    return SimpleNamespace(type=entry["type"], ctx=entry.get("ctx", {}))


def refused_code(response, name):
    """``detail`` without printing the body of an answer that was not refused."""
    status = response.status_code
    assert status == REFUSALS[name]["status"]
    code = response.json()["detail"]["code"]
    assert code == name


def test_a_user_row_carries_exactly_the_contract_fields(client, admin):
    listed = ok(call(client, admin, "GET", "/admin/users"))["users"]
    assert [sorted(row) for row in listed] == [sorted(CONTRACT["userFields"])]


def test_every_contract_role_is_listed_and_can_be_unlocked(client, db, settings, admin):
    for role in CONTRACT["userRoles"]:
        user = make_staff(db, settings, role=role)
        answer = call(client, admin, "POST", f"/staff/users/{user.id}/unlock")
        assert ok(answer) == CONTRACT["unlockAnswer"]
    listed = ok(call(client, admin, "GET", "/admin/users"))["users"]
    assert {row["role"] for row in listed} == set(CONTRACT["userRoles"])


def test_a_created_user_carries_exactly_the_contract_fields_and_the_list_has_no_secret(
    client, admin
):
    branch = create_branch(client, admin)
    for role in CONTRACT["createUserRoles"]:
        branch_id = branch["id"] if role == "staff" else None
        response = new_user(
            client, admin, role=role, email=f"{role}@example.invalid", branch_id=branch_id
        )
        status, names = response.status_code, sorted(response.json())
        assert status == 201
        assert names == sorted(CONTRACT["createdUserFields"])
    listed = ok(call(client, admin, "GET", "/admin/users"))["users"]
    assert all(set(row) == set(CONTRACT["userFields"]) for row in listed)


def test_only_the_contract_roles_can_be_created(client, admin):
    for role in set(CONTRACT["userRoles"]) - set(CONTRACT["createUserRoles"]):
        assert refused_user(new_user(client, admin, role=role), "role").type == "literal_error"


@pytest.mark.parametrize("field", ["email", "password", "name"])
def test_a_too_long_user_field_names_the_contract_limit(client, admin, field):
    limit = CONTRACT["limits"][field]["max_length"]
    value = "x" * (limit + 1) if field != "email" else "x" * limit + "@example.invalid"
    refusal = refused_user(new_user(client, admin, **{field: value}), field)
    assert refusal.type == "string_too_long"
    assert refusal.ctx["max_length"] == limit


def test_a_short_password_names_the_contract_limit(client, admin):
    limit = CONTRACT["limits"]["password"]["min_length"]
    refusal = refused_user(new_user(client, admin, password="x" * (limit - 1)), "password")
    assert refusal.type == "string_too_short"
    assert refusal.ctx["min_length"] == limit


def test_an_email_that_is_not_one_is_the_contract_type(client, admin):
    refusal = refused_user(new_user(client, admin, email="not-an-email"), "email")
    assert refusal.type == CONTRACT["emailType"]


def test_a_duplicate_email_and_an_unknown_branch_carry_their_codes(client, admin):
    status = new_user(client, admin).status_code
    assert status == 201
    refused_code(new_user(client, admin), "already_exists")
    unknown = new_user(
        client, admin, role="staff", email="second.user@example.invalid", branch_id=999_999
    )
    refused_code(unknown, "not_found")


def change_user(client, admin, user_id, **body):
    return call(client, admin, "PATCH", f"/admin/users/{user_id}", body)


def test_a_changed_user_carries_exactly_the_contract_fields(client, db, settings, admin):
    desk = make_staff(db, settings, role="staff")
    names = sorted(ok(change_user(client, admin, desk.id, active=False)))
    assert names == sorted(CONTRACT["userFields"])
    taken = client.app.openapi()["components"]["schemas"]["UserUpdate"]["properties"]
    assert sorted(taken) == sorted(CONTRACT["updateUserFields"])


def test_only_the_contract_roles_can_be_given(client, db, settings, admin):
    desk = make_staff(db, settings, role="staff")
    for role in set(CONTRACT["userRoles"]) - set(CONTRACT["createUserRoles"]):
        refusal = refused_user(change_user(client, admin, desk.id, role=role), "role")
        assert refusal.type == "literal_error"


def test_a_refused_user_change_carries_its_code(client, db, settings, admin):
    other = make_staff(db, settings, role="admin")
    desk = make_staff(db, settings, role="staff")
    branch = create_branch(client, admin)["id"]
    refused_code(change_user(client, admin, admin.user.id, active=False), "cannot_change_self")
    refused_code(change_user(client, admin, 999_999, active=False), "not_found")
    refused_code(change_user(client, admin, other.id, role="staff"), "branch_required")
    refused_code(
        change_user(client, admin, desk.id, role="staff", branch_id=branch), "branch_not_allowed"
    )


def test_removing_the_last_active_admin_is_last_active_admin(client, db, settings, admin):
    """Over HTTP the caller is always another active admin, except when they are turned off while
    their request waits (test_admin_user_update.py). Here the rule is asked directly."""
    other = make_staff(db, settings, role="admin")
    with db.begin() as conn:
        conn.execute(text("UPDATE users SET active = false WHERE id = :i"), {"i": admin.user.id})
        with pytest.raises(AdminError) as refused:
            update_user(conn, admin.user.id, datetime.now(UTC), other.id, {"active": False})
    assert refused.value.code == "last_active_admin"
    assert refused.value.status == REFUSALS["last_active_admin"]["status"]


def test_unlocking_your_own_account_is_cannot_unlock_self(client, admin):
    detail(
        call(client, admin, "POST", f"/staff/users/{admin.user.id}/unlock"), "cannot_unlock_self"
    )


def test_stf12_every_break_glass_route_is_in_the_contract_and_refuses_an_admin(client, admin):
    expected = CONTRACT["breakGlass"]
    published = [path for path in client.app.openapi()["paths"] if "break-glass" in path]
    assert sorted(re.sub(r"\{\w+\}", "{id}", path) for path in published) == expected["routes"]
    for route in expected["routes"]:
        response = client.post(
            route.replace("{id}", str(admin.user.id)),
            json={"reason": "Checking that an admin is refused here."},
            headers=admin.headers,
        )
        assert response.status_code == expected["status"]
        assert response.json()["detail"]["code"] == expected["code"]


def test_unlocking_an_unknown_account_is_not_found(client, admin):
    detail(call(client, admin, "POST", "/staff/users/999999/unlock"), "not_found")


def test_a_lockout_shows_as_locked_and_alerts_with_exactly_the_contract_fields(
    client, clock, db, settings, admin
):
    """AUTH-25, AUTH-23; no patient identity: an alert is an id, kind, account id and time."""
    locked = make_staff(db, settings)
    fail_logins(client, clock, locked, 5)
    rows = ok(call(client, admin, "GET", "/admin/users"))["users"]
    assert {row["id"]: row["locked"] for row in rows} == {admin.user.id: False, locked.id: True}

    alerts = ok(call(client, admin, "GET", "/staff/alerts"))["alerts"]
    assert [sorted(alert) for alert in alerts] == [sorted(CONTRACT["alertFields"])]
    assert [alert["kind"] for alert in alerts] == CONTRACT["alertKinds"]
    assert alerts[0]["user_id"] == locked.id
    assert datetime.fromisoformat(alerts[0]["created_at"]).utcoffset().total_seconds() == 0

    ok(call(client, admin, "POST", f"/staff/users/{locked.id}/unlock"))
    rows = ok(call(client, admin, "GET", "/admin/users"))["users"]
    assert not any(row["locked"] for row in rows)
