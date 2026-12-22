"""STF-17 to STF-20 and AVL-10: admin configuration (plan sections 6, 9.8 and 12).

An admin adds branches, shifts, doctors, services, prices, policies and staff accounts through
the API. What they change is read by the catalog and availability code on the next request, so
nothing here needs a deploy. Emails, passwords and names are invented.
"""

from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from app.auth.totp import code_at
from tests.auth_helpers import bearer as patient_bearer
from tests.auth_helpers import login as patient_login
from tests.auth_helpers import phone
from tests.factories import make_account, make_appointment, make_specialty
from tests.staff_helpers import PASSWORD, audit_rows, bearer, login, make_staff

IST = ZoneInfo("Asia/Kolkata")
TODAY = date(2026, 3, 2)  # the test clock starts at 09:00 IST on this Monday
HOURS = {"days": "daily", "from": "08:00", "to": "20:00"}
NEW_BRANCH = {
    "name": "Lakeside Branch",
    "address": "3 Sample Lane, Exampleville",
    "phone": "+91 00000 00003",
    "emergency_contact": "+91 00000 00103",
    "timezone": "Asia/Kolkata",
    "staffed_hours": HOURS,
}


@pytest.fixture
def admin(client, db, settings, clock):
    user = make_staff(db, settings, role="admin")
    return SimpleNamespace(user=user, headers=bearer(login(client, clock, user)))


@pytest.fixture
def base(db):
    """What an admin builds on: one specialty. (Specialties are not an admin screen.)"""
    with db.begin() as conn:
        return SimpleNamespace(specialty=make_specialty(conn, "General"))


def call(client, admin, method, path, json=None, **kwargs):
    return client.request(method, path, json=json, headers=admin.headers, **kwargs)


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def create_branch(client, admin, **overrides) -> dict:
    return ok(call(client, admin, "POST", "/admin/branches", {**NEW_BRANCH, **overrides}), 201)


def create_shift(client, admin, name="Morning", start="06:00", end="14:00") -> dict:
    body = {"name": name, "start_time": start, "end_time": end}
    return ok(call(client, admin, "POST", "/admin/shifts", body), 201)


def create_service(client, admin, base, **overrides) -> dict:
    body = {
        "name": "General consultation",
        "specialty_id": base.specialty,
        "appointment_type": "consultation",
        "duration_min": 30,
        "price": "500.00",
        **overrides,
    }
    return ok(call(client, admin, "POST", "/admin/services", body), 201)


def create_doctor(client, admin, base, branch, shift, services, **overrides) -> dict:
    body = {
        "branch_id": branch["id"],
        "specialty_id": base.specialty,
        "shift_id": shift["id"],
        "display_name": "Dr. Sample Person",
        "service_ids": [s["id"] for s in services],
        **overrides,
    }
    return ok(call(client, admin, "POST", "/admin/doctors", body), 201)


def new_clinic(client, admin, base) -> SimpleNamespace:
    """A branch with one doctor on the morning shift offering one service, not yet active."""
    branch = create_branch(client, admin)
    shift = create_shift(client, admin)
    service = create_service(client, admin, base)
    doctor = create_doctor(client, admin, base, branch, shift, [service])
    return SimpleNamespace(branch=branch, shift=shift, service=service, doctor=doctor)


def patient_headers(client, sms) -> dict[str, str]:
    return patient_bearer(patient_login(client, sms, phone(700)))


def audit_for(db, action: str) -> list:
    return audit_rows(db, action)


# ---- who can reach the admin routes ----

ADMIN_ROUTES = [
    ("GET", "/admin/branches"),
    ("POST", "/admin/branches"),
    ("GET", "/admin/policies"),
    ("PUT", "/admin/policies/booking_window_days"),
    ("DELETE", "/admin/doctors/1/services/1"),
    ("GET", "/admin/services"),
    ("GET", "/admin/users"),
    ("POST", "/admin/users"),
    ("PATCH", "/admin/users/1"),
]


@pytest.mark.parametrize(("method", "path"), ADMIN_ROUTES)
def test_admin_routes_refuse_a_request_with_no_session(client, method, path):
    assert client.request(method, path, json={}).status_code == 401


@pytest.mark.parametrize("role", ["staff", "privacy_officer"])
def test_admin_routes_refuse_other_staff_roles(client, db, settings, clock, role):
    user = make_staff(db, settings, role=role)
    headers = bearer(login(client, clock, user))
    for method, path in ADMIN_ROUTES:
        assert client.request(method, path, json={}, headers=headers).status_code == 403


def test_admin_routes_refuse_a_patient_session(client, sms):
    headers = patient_headers(client, sms)
    assert client.get("/admin/branches", headers=headers).status_code == 401


# ---- STF-17: a new branch goes live with no code change ----


def test_stf17_a_new_branch_is_offered_by_the_catalog_once_it_is_activated(client, admin, base):
    clinic = new_clinic(client, admin, base)
    branch_id = clinic.branch["id"]
    assert clinic.branch["active"] is False

    # Built but not live: the assistant's catalog reads do not offer it yet.
    assert branch_id not in [b["id"] for b in client.get("/branches").json()["branches"]]
    assert client.get(f"/branches/{branch_id}").status_code == 404
    assert client.get("/doctors", params={"branch_id": branch_id}).json()["doctors"] == []

    activated = ok(call(client, admin, "POST", f"/admin/branches/{branch_id}/activate"))
    assert activated["active"] is True

    offered = client.get("/branches").json()["branches"]
    assert branch_id in [b["id"] for b in offered]
    info = client.get(f"/branches/{branch_id}").json()
    assert info["name"] == "Lakeside Branch"
    assert info["staffed_hours"] == HOURS
    doctors = client.get("/doctors", params={"branch_id": branch_id}).json()["doctors"]
    assert [d["id"] for d in doctors] == [clinic.doctor["id"]]


def test_stf17_a_patient_can_find_times_at_the_new_branch(client, sms, admin, base):
    clinic = new_clinic(client, admin, base)
    branch_id = clinic.branch["id"]
    ok(call(client, admin, "POST", f"/admin/branches/{branch_id}/activate"))

    tomorrow = (TODAY + timedelta(days=1)).isoformat()
    response = client.get(
        "/availability",
        headers=patient_headers(client, sms),
        params={
            "branch_id": branch_id,
            "service_id": clinic.service["id"],
            "date_from": tomorrow,
            "date_to": tomorrow,
        },
    )
    slots = ok(response)["slots"]
    assert slots
    assert {slot["doctor_id"] for slot in slots} == {clinic.doctor["id"]}
    assert slots[0]["start_local"].startswith(f"{tomorrow}T06:00")  # the new morning shift


def test_stf17_the_new_branch_can_have_its_own_staff_account(client, db, admin, base):
    branch = create_branch(client, admin)
    body = {
        "role": "staff",
        "email": "desk@example.invalid",
        "password": PASSWORD,
        "branch_id": branch["id"],
        "name": "Front Desk",
    }
    created = ok(call(client, admin, "POST", "/admin/users", body), 201)
    assert created["role"] == "staff"
    assert created["branch_id"] == branch["id"]
    with db.connect() as conn:
        row = conn.execute(
            text("SELECT role, branch_id FROM users WHERE id = :i"), {"i": created["user_id"]}
        ).one()
    assert (row.role, row.branch_id) == ("staff", branch["id"])


def test_a_branch_cannot_be_activated_without_staffed_hours_or_a_doctor(client, admin, base):
    bare = create_branch(client, admin, name="Bare Branch", staffed_hours=None)
    refused = call(client, admin, "POST", f"/admin/branches/{bare['id']}/activate")
    assert refused.status_code == 422
    assert set(refused.json()["detail"]["missing"]) == {"staffed_hours", "doctor"}
    assert call(client, admin, "GET", "/admin/branches").json()["branches"][0]["active"] is False


def test_branch_details_and_staffed_hours_can_be_changed(client, admin, base):
    branch = create_branch(client, admin)
    changed = ok(
        call(
            client,
            admin,
            "PATCH",
            f"/admin/branches/{branch['id']}",
            {
                "phone": "+91 00000 00004",
                "staffed_hours": {"days": ["mon", "tue", "wed"], "from": "09:00", "to": "17:30"},
            },
        )
    )
    assert changed["phone"] == "+91 00000 00004"
    assert changed["staffed_hours"] == {
        "days": ["mon", "tue", "wed"],
        "from": "09:00",
        "to": "17:30",
    }
    assert changed["name"] == "Lakeside Branch"  # untouched fields stay


def test_saved_staffed_hours_are_read_by_the_handoff_desk_code(client, admin):
    """The hours an admin saves are the ones the handoff inbox reads (``app.staffed_hours``)."""
    from datetime import UTC, datetime

    from app.staffed_hours import desk_is_staffed, next_desk_opening

    night_shift = {"days": ["mon", "tue"], "from": "22:00", "to": "06:00"}
    branch = create_branch(client, admin, staffed_hours=night_shift)
    stored = ok(call(client, admin, "GET", "/admin/branches"))["branches"][0]["staffed_hours"]
    assert stored == night_shift
    ist = ZoneInfo("Asia/Kolkata")
    monday_2330 = datetime(2026, 3, 2, 23, 30, tzinfo=ist).astimezone(UTC)
    tuesday_0100 = datetime(2026, 3, 3, 1, 0, tzinfo=ist).astimezone(UTC)  # still Monday's window
    wednesday_0100 = datetime(2026, 3, 4, 1, 0, tzinfo=ist).astimezone(UTC)  # Tuesday's window
    thursday_0100 = datetime(2026, 3, 5, 1, 0, tzinfo=ist).astimezone(UTC)
    tz = branch["timezone"]
    assert desk_is_staffed(stored, tz, monday_2330)
    assert desk_is_staffed(stored, tz, tuesday_0100)
    assert desk_is_staffed(stored, tz, wednesday_0100)
    assert not desk_is_staffed(stored, tz, thursday_0100)
    assert next_desk_opening(stored, tz, thursday_0100) is not None

    around_the_clock = {"days": "daily", "from": "00:00", "to": "24:00"}
    ok(
        call(
            client,
            admin,
            "PATCH",
            f"/admin/branches/{branch['id']}",
            {"staffed_hours": around_the_clock},
        )
    )
    assert desk_is_staffed(around_the_clock, tz, thursday_0100)


@pytest.mark.parametrize(
    "hours",
    [
        {"days": "daily", "from": "25:00", "to": "20:00"},
        {"days": "daily", "from": "08:00", "to": "08:00"},
        {"days": ["funday"], "from": "08:00", "to": "20:00"},
        {"days": [0, 1], "from": "08:00", "to": "20:00"},  # weekdays are named, not numbered
        {"days": ["mon", "mon"], "from": "08:00", "to": "20:00"},
        {"days": "daily", "from": "24:00", "to": "20:00"},
        {"days": "sometimes", "from": "08:00", "to": "20:00"},
        {"from": "08:00", "to": "20:00"},
    ],
)
def test_staffed_hours_must_be_well_formed(client, admin, hours):
    response = call(
        client, admin, "POST", "/admin/branches", {**NEW_BRANCH, "staffed_hours": hours}
    )
    assert response.status_code == 422


def test_a_branch_needs_a_real_timezone_and_a_unique_name(client, admin):
    create_branch(client, admin)
    assert call(client, admin, "POST", "/admin/branches", {**NEW_BRANCH}).status_code == 409
    bad_zone = {**NEW_BRANCH, "name": "Other", "timezone": "Mars/Olympus"}
    assert call(client, admin, "POST", "/admin/branches", bad_zone).status_code == 422


def test_a_branch_with_upcoming_appointments_cannot_be_deactivated(client, db, admin, base):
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
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "has_upcoming_appointments"
    assert "Test Patient" not in refused.text  # counts only, never patient detail

    with db.begin() as conn:
        conn.execute(text("UPDATE appointments SET status = 'cancelled'"))
    assert (
        ok(call(client, admin, "POST", f"/admin/branches/{branch_id}/deactivate"))["active"]
        is False
    )
    assert branch_id not in [b["id"] for b in client.get("/branches").json()["branches"]]


# ---- shifts and doctors ----


def test_a_new_doctor_gets_working_hours_from_the_shift(client, db, admin, base):
    branch = create_branch(client, admin)
    overnight = create_shift(client, admin, "Overnight", "22:00", "06:00")
    assert overnight["crosses_midnight"] is True
    service = create_service(client, admin, base)
    doctor = create_doctor(client, admin, base, branch, overnight, [service], weekdays=[0, 2, 4])
    with db.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT weekday, start_time, end_time FROM working_hours "
                "WHERE doctor_id = :d ORDER BY weekday"
            ),
            {"d": doctor["id"]},
        ).all()
    assert [(r.weekday, r.start_time, r.end_time) for r in rows] == [
        (day, time(22, 0), time(6, 0)) for day in (0, 2, 4)
    ]


def test_a_shift_in_use_cannot_be_edited_but_an_unused_one_can(client, admin, base):
    clinic = new_clinic(client, admin, base)
    spare = create_shift(client, admin, "Afternoon", "14:00", "22:00")
    in_use = call(
        client, admin, "PATCH", f"/admin/shifts/{clinic.shift['id']}", {"end_time": "15:00"}
    )
    assert in_use.status_code == 409
    assert in_use.json()["detail"]["code"] == "shift_in_use"

    edited = ok(call(client, admin, "PATCH", f"/admin/shifts/{spare['id']}", {"end_time": "21:00"}))
    assert (edited["start_time"], edited["end_time"]) == ("14:00", "21:00")
    listed = ok(call(client, admin, "GET", "/admin/shifts"))["shifts"]
    assert {s["name"] for s in listed} == {"Morning", "Afternoon"}


def test_patching_a_shift_to_equal_times_is_refused(client, admin, base):
    spare = create_shift(client, admin, "Afternoon", "14:00", "22:00")
    refused = call(client, admin, "PATCH", f"/admin/shifts/{spare['id']}", {"end_time": "14:00"})
    assert refused.status_code == 422
    listed = ok(call(client, admin, "GET", "/admin/shifts"))["shifts"]
    afternoon = next(s for s in listed if s["id"] == spare["id"])
    assert (afternoon["start_time"], afternoon["end_time"]) == ("14:00", "22:00")
    assert afternoon["crosses_midnight"] is False


def test_a_doctor_is_validated_against_real_branches_services_and_shifts(client, admin, base):
    clinic = new_clinic(client, admin, base)
    body = {
        "branch_id": clinic.branch["id"],
        "specialty_id": base.specialty,
        "shift_id": clinic.shift["id"],
        "display_name": "Dr. Other",
        "service_ids": [clinic.service["id"]],
    }
    for field, value in [("branch_id", 9999), ("shift_id", 9999), ("service_ids", [9999])]:
        response = call(client, admin, "POST", "/admin/doctors", {**body, field: value})
        assert response.status_code == 404, field
    assert (
        call(client, admin, "POST", "/admin/doctors", {**body, "weekdays": [7]}).status_code == 422
    )


def test_a_doctor_with_upcoming_appointments_cannot_be_deactivated(client, db, admin, base):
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
    path = f"/admin/doctors/{clinic.doctor['id']}"
    assert call(client, admin, "PATCH", path, {"active": False}).status_code == 409
    renamed = ok(call(client, admin, "PATCH", path, {"display_name": "Dr. Renamed"}))
    assert renamed["display_name"] == "Dr. Renamed"
    with db.begin() as conn:
        conn.execute(text("UPDATE appointments SET status = 'cancelled'"))
    assert ok(call(client, admin, "PATCH", path, {"active": False}))["active"] is False


def test_116_an_appointment_in_progress_blocks_deactivating_its_doctor_and_branch(
    client, db, admin, base, clock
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
            start_at=clock.now() - timedelta(minutes=10),  # started, ends in 20 minutes
            doctor_id=clinic.doctor["id"],
            service_id=clinic.service["id"],
            branch_id=branch_id,
        )
    path = f"/admin/doctors/{clinic.doctor['id']}"
    assert call(client, admin, "PATCH", path, {"active": False}).status_code == 409
    assert call(client, admin, "POST", f"/admin/branches/{branch_id}/deactivate").status_code == 409


# ---- STF-18: prices ----


@pytest.fixture
def priced(client, db, admin, base):
    """An active branch with a doctor and a 500.00 service, ready to quote."""
    clinic = new_clinic(client, admin, base)
    ok(call(client, admin, "POST", f"/admin/branches/{clinic.branch['id']}/activate"))
    return clinic


def quoted(client, service_id, doctor_id=None) -> str:
    params = {} if doctor_id is None else {"doctor_id": doctor_id}
    return client.get(f"/services/{service_id}", params=params).json()["price"]


def test_stf18_a_new_service_price_is_what_the_assistant_quotes_next(client, admin, priced):
    service_id = priced.service["id"]
    assert quoted(client, service_id) == "500.00"
    changed = ok(call(client, admin, "PATCH", f"/admin/services/{service_id}", {"price": "650.00"}))
    assert changed["price"] == "650.00"
    assert quoted(client, service_id) == "650.00"
    assert quoted(client, service_id, priced.doctor["id"]) == "650.00"
    listed = client.get("/services", params={"query": "General"}).json()["services"]
    assert [s["price"] for s in listed] == ["650.00"]


def test_stf18_a_per_doctor_override_is_quoted_for_that_doctor_only(client, admin, priced):
    service_id, doctor_id = priced.service["id"], priced.doctor["id"]
    path = f"/admin/doctors/{doctor_id}/services/{service_id}"
    ok(call(client, admin, "PUT", path, {"price_override": "900.00"}))
    assert quoted(client, service_id, doctor_id) == "900.00"
    assert quoted(client, service_id) == "500.00"  # the "from" price carries no override
    doctor = client.get(f"/doctors/{doctor_id}").json()
    assert [s["price"] for s in doctor["services"]] == ["900.00"]

    ok(call(client, admin, "PUT", path, {"price_override": None}))  # clear it
    assert quoted(client, service_id, doctor_id) == "500.00"


def test_stf18_a_service_can_be_added_to_a_doctor_by_setting_its_override(
    client, admin, base, priced
):
    other = create_service(client, admin, base, name="Follow-up", price="300.00")
    path = f"/admin/doctors/{priced.doctor['id']}/services/{other['id']}"
    ok(call(client, admin, "PUT", path, {"price_override": None}))
    names = [s["name"] for s in client.get(f"/doctors/{priced.doctor['id']}").json()["services"]]
    assert names == ["Follow-up", "General consultation"]


def test_an_admin_can_unassign_a_service_from_a_doctor(client, db, admin, priced):
    service_id, doctor_id = priced.service["id"], priced.doctor["id"]
    path = f"/admin/doctors/{doctor_id}/services/{service_id}"
    ok(call(client, admin, "PUT", path, {"price_override": "900.00"}))
    result = ok(call(client, admin, "DELETE", path))
    assert result == {"doctor_id": doctor_id, "service_id": service_id, "assigned": False}
    assert client.get(f"/doctors/{doctor_id}").json()["services"] == []
    (entry,) = audit_for(db, "admin.doctor_service.unassign")
    assert entry.entity_id == f"{doctor_id}:{service_id}"
    assert call(client, admin, "DELETE", path).status_code == 404  # already gone
    ok(call(client, admin, "PUT", path, {"price_override": None}))  # can be offered again


def test_unassigning_an_unknown_doctor_or_service_link_is_not_found(client, admin, priced):
    doctor_id = priced.doctor["id"]
    assert call(client, admin, "DELETE", "/admin/doctors/999999/services/1").status_code == 404
    assert (
        call(client, admin, "DELETE", f"/admin/doctors/{doctor_id}/services/999999").status_code
        == 404
    )


def test_a_service_with_upcoming_appointments_cannot_be_unassigned(client, db, admin, base):
    clinic = new_clinic(client, admin, base)
    doctor_id, service_id = clinic.doctor["id"], clinic.service["id"]
    with db.begin() as conn:
        account, profile = make_account(conn)
        make_appointment(
            conn,
            account_id=account,
            profile_id=profile,
            start_at=datetime(2026, 3, 3, 4, 0, tzinfo=IST),
            doctor_id=doctor_id,
            service_id=service_id,
            branch_id=clinic.branch["id"],
        )
    path = f"/admin/doctors/{doctor_id}/services/{service_id}"
    refused = call(client, admin, "DELETE", path)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "has_upcoming_appointments"
    with db.begin() as conn:
        conn.execute(text("UPDATE appointments SET status = 'cancelled'"))
    ok(call(client, admin, "DELETE", path))


@pytest.mark.parametrize("price", ["-1.00", "abc", "1.234", "100000000000.00", None])
def test_a_price_must_be_a_non_negative_amount_in_rupees_and_paise(client, admin, priced, price):
    response = call(
        client, admin, "PATCH", f"/admin/services/{priced.service['id']}", {"price": price}
    )
    assert response.status_code == 422
    assert quoted(client, priced.service["id"]) == "500.00"


def test_a_service_can_be_taken_off_sale(client, admin, priced):
    service_id = priced.service["id"]
    ok(call(client, admin, "PATCH", f"/admin/services/{service_id}", {"active": False}))
    assert client.get(f"/services/{service_id}").status_code == 404
    assert call(client, admin, "GET", "/admin/services").json()["services"][0]["active"] is False


def test_duration_plus_buffer_cannot_exceed_a_day(client, admin, base, priced):
    too_long = {"duration_min": 1000, "buffer_min": 500}
    refused = create_service_raw(client, admin, base, **too_long)
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "invalid_service"
    path = f"/admin/services/{priced.service['id']}"
    ok(call(client, admin, "PATCH", path, {"duration_min": 1000}))
    refused = call(client, admin, "PATCH", path, {"buffer_min": 500})
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "invalid_service"
    assert (
        call(client, admin, "PATCH", path, {"duration_min": 1000, "buffer_min": 440}).status_code
        == 200
    )
    assert call(client, admin, "PATCH", path, {"buffer_min": 441}).status_code == 422


def create_service_raw(client, admin, base, **overrides):
    body = {
        "name": "Long service",
        "specialty_id": base.specialty,
        "appointment_type": "consultation",
        "duration_min": 30,
        "price": "500.00",
        **overrides,
    }
    return call(client, admin, "POST", "/admin/services", body)


def test_an_inactive_service_cannot_be_linked_to_a_doctor(client, admin, base):
    clinic = new_clinic(client, admin, base)
    off = create_service(client, admin, base, name="Retired")
    ok(call(client, admin, "PATCH", f"/admin/services/{off['id']}", {"active": False}))
    body = {
        "branch_id": clinic.branch["id"],
        "specialty_id": base.specialty,
        "shift_id": clinic.shift["id"],
        "display_name": "Dr. Other",
        "service_ids": [off["id"]],
    }
    created = call(client, admin, "POST", "/admin/doctors", body)
    assert created.status_code == 409
    assert created.json()["detail"]["code"] == "service_inactive"
    path = f"/admin/doctors/{clinic.doctor['id']}/services/{off['id']}"
    linked = call(client, admin, "PUT", path, {"price_override": None})
    assert linked.status_code == 409
    assert linked.json()["detail"]["code"] == "service_inactive"


def test_the_admin_list_routes_do_not_open_write_transactions(client, admin, base, monkeypatch):
    engine = client.app.state.engine
    begun = []
    real_begin = engine.begin
    monkeypatch.setattr(engine, "begin", lambda *a, **k: begun.append(1) or real_begin(*a, **k))
    ok(call(client, admin, "GET", "/admin/monitoring"))  # a read with no change of its own
    baseline = len(begun)  # the session check and its bookkeeping
    for path in ("branches", "shifts", "services", "doctors", "policies", "users"):
        begun.clear()
        ok(call(client, admin, "GET", f"/admin/{path}"))
        assert len(begun) == baseline, path


# ---- STF-19 and AVL-10: policies ----


def policy_row(db, key):
    with db.connect() as conn:
        return conn.execute(
            text("SELECT id, value, body, version, updated_by FROM policies WHERE key = :k"),
            {"k": key},
        ).one()


def test_avl10_the_booking_window_policy_applies_at_once_and_is_audited(
    client, db, sms, admin, priced
):
    headers = patient_headers(client, sms)
    day_90 = TODAY + timedelta(days=90)

    def offered(on: date) -> bool:
        response = client.get(
            "/availability",
            headers=headers,
            params={
                "branch_id": priced.branch["id"],
                "service_id": priced.service["id"],
                "date_from": on.isoformat(),
                "date_to": on.isoformat(),
            },
        )
        return bool(ok(response)["slots"])

    assert not offered(day_90)  # outside the default 60-day window
    changed = ok(call(client, admin, "PUT", "/admin/policies/booking_window_days", {"value": 90}))
    assert changed["value"] == 90
    assert changed["version"] == 2
    assert offered(day_90)
    assert not offered(day_90 + timedelta(days=1))

    (entry,) = audit_for(db, "admin.policy.update")
    assert entry.actor == f"user:{admin.user.id}"
    assert (entry.entity, entry.before["value"], entry.after["value"]) == (
        "policy",
        60,
        90,
    )


def test_stf19_a_notice_policy_change_moves_the_earliest_bookable_time(client, sms, admin, priced):
    headers = patient_headers(client, sms)
    params = {
        "branch_id": priced.branch["id"],
        "service_id": priced.service["id"],
        "date_from": TODAY.isoformat(),
        "date_to": TODAY.isoformat(),
    }

    def first_time() -> str:
        slots = ok(client.get("/availability", headers=headers, params=params))["slots"]
        return slots[0]["start_local"][11:16]

    assert first_time() == "11:00"  # 09:00 now, two hours' notice, shift 06:00 to 14:00
    ok(call(client, admin, "PUT", "/admin/policies/min_notice_hours", {"value": 4}))
    assert first_time() == "13:00"


def test_policy_text_is_stored_and_versioned_beside_the_typed_value(client, db, admin):
    path = "/admin/policies/cancellation_policy"
    created = ok(
        call(
            client, admin, "PUT", path, {"title": "Cancellation policy", "body": "Cancel any time."}
        )
    )
    assert (created["version"], created["body"], created["value"]) == (1, "Cancel any time.", None)
    changed = ok(call(client, admin, "PUT", path, {"body": "Cancel up to the start time."}))
    assert changed["version"] == 2
    assert (
        client.get("/policies/cancellation_policy").json()["body"] == "Cancel up to the start time."
    )

    policy_id = policy_row(db, "cancellation_policy").id
    with db.connect() as conn:
        versions = conn.execute(
            text("SELECT version, body FROM policy_versions WHERE policy_id = :p ORDER BY version"),
            {"p": policy_id},
        ).all()
    assert [tuple(v) for v in versions] == [
        (1, "Cancel any time."),
        (2, "Cancel up to the start time."),
    ]


def test_a_policy_keeps_every_earlier_version_including_the_original(client, db, admin):
    ok(call(client, admin, "PUT", "/admin/policies/hold_minutes", {"value": 8}))
    ok(call(client, admin, "PUT", "/admin/policies/hold_minutes", {"value": 9}))
    policy_id = policy_row(db, "hold_minutes").id
    with db.connect() as conn:
        versions = conn.execute(
            text(
                "SELECT version, value, changed_by FROM policy_versions "
                "WHERE policy_id = :p ORDER BY version"
            ),
            {"p": policy_id},
        ).all()
    assert [(v.version, v.value) for v in versions] == [(1, 5), (2, 8), (3, 9)]
    assert versions[0].changed_by is None  # the shipped default has no author
    assert [v.changed_by for v in versions[1:]] == [admin.user.id] * 2
    assert policy_row(db, "hold_minutes").updated_by == admin.user.id


def test_saving_a_policy_with_its_current_value_changes_nothing(client, db, admin):
    ok(call(client, admin, "PUT", "/admin/policies/hold_minutes", {"value": 5}))
    assert policy_row(db, "hold_minutes").version == 1
    assert audit_for(db, "admin.policy.update") == []


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("booking_window_days", "ninety"),
        ("booking_window_days", True),
        ("booking_window_days", 0),
        ("booking_window_days", -5),
        ("booking_window_days", 2.5),
        ("min_notice_hours", -1),
        ("hold_minutes", None),
    ],
)
def test_a_policy_value_must_fit_its_type(client, db, admin, key, value):
    before = policy_row(db, key)
    assert call(client, admin, "PUT", f"/admin/policies/{key}", {"value": value}).status_code == 422
    assert policy_row(db, key).version == before.version


def test_cancel_until_start_is_no_longer_an_admin_policy(client, db, admin):
    """D57: the setting was never read. A stale stored row is listed as text only and a value
    edit is refused; nothing in the backend reads it."""
    from app.defaults import POLICIES

    assert "cancel_until_start" not in {key for key, _t, _v in POLICIES}
    with db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO policies (key, title, value) "
                "VALUES ('cancel_until_start', 't', 'true')"
            )
        )
    listed = ok(call(client, admin, "GET", "/admin/policies"))["policies"]
    assert "cancel_until_start" in {p["key"] for p in listed}
    response = call(client, admin, "PUT", "/admin/policies/cancel_until_start", {"value": False})
    assert response.status_code == 422


def test_policy_rules_cannot_be_invented(client, admin):
    """A key the backend does not know cannot carry a typed value: no gate would read it."""
    response = call(client, admin, "PUT", "/admin/policies/surprise_rule", {"value": 3})
    assert response.status_code == 422
    assert call(client, admin, "PUT", "/admin/policies/hold_minutes", {}).status_code == 422


def test_every_shipped_policy_has_a_value_rule():
    """A default added to app/defaults.py without a rule here could not be edited by an admin."""
    from app.admin_config import POLICY_RULES
    from app.defaults import POLICIES

    assert {key for key, _title, _value in POLICIES} == set(POLICY_RULES)


def test_all_policies_can_be_listed(client, admin):
    policies = ok(call(client, admin, "GET", "/admin/policies"))["policies"]
    assert {"booking_window_days", "min_notice_hours", "hold_minutes"} <= {
        p["key"] for p in policies
    }


# ---- STF-20: every admin change is audited with before and after ----


def test_stf20_each_kind_of_change_is_audited_with_before_and_after(client, db, admin, base):
    clinic = new_clinic(client, admin, base)
    branch_id, service_id, doctor_id = (
        clinic.branch["id"],
        clinic.service["id"],
        clinic.doctor["id"],
    )
    call(client, admin, "PATCH", f"/admin/branches/{branch_id}", {"phone": "+91 00000 00005"})
    call(client, admin, "POST", f"/admin/branches/{branch_id}/activate")
    call(client, admin, "PATCH", f"/admin/services/{service_id}", {"price": "550.00"})
    call(
        client,
        admin,
        "PUT",
        f"/admin/doctors/{doctor_id}/services/{service_id}",
        {"price_override": "700.00"},
    )
    call(client, admin, "PATCH", f"/admin/doctors/{doctor_id}", {"bio": "Sample bio"})
    call(client, admin, "PUT", "/admin/policies/max_reschedules", {"value": 3})

    with db.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT actor, action, entity, entity_id, before, after FROM audit_log ORDER BY id"
            )
        ).all()
    by_action = {}
    for row in rows:
        by_action.setdefault(row.action, []).append(row)
    actor = f"user:{admin.user.id}"
    assert {r.actor for r in rows if r.action.startswith("admin.")} == {actor}

    (create,) = by_action["admin.branch.create"]
    assert create.before is None and create.after["name"] == "Lakeside Branch"
    (update,) = by_action["admin.branch.update"]
    assert update.before["phone"] == "+91 00000 00003"
    assert update.after["phone"] == "+91 00000 00005"
    (activate,) = by_action["admin.branch.activate"]
    assert (activate.before["active"], activate.after["active"]) == (False, True)
    price = [r for r in by_action["admin.service.update"]]
    assert (price[0].before["price"], price[0].after["price"]) == ("500.00", "550.00")
    (override,) = by_action["admin.doctor_service.set"]
    assert override.before == {"price_override": None}  # the doctor already offered it
    assert override.after["price_override"] == "700.00"
    assert override.entity_id == f"{doctor_id}:{service_id}"
    assert by_action["admin.shift.create"] and by_action["admin.service.create"]
    assert by_action["admin.doctor.create"] and by_action["admin.doctor.update"]
    (policy,) = by_action["admin.policy.update"]
    assert (policy.before["value"], policy.after["value"]) == (2, 3)


def test_stf20_a_failed_change_leaves_no_trace(client, db, admin):
    call(client, admin, "POST", "/admin/branches", {**NEW_BRANCH, "timezone": "Mars/Olympus"})
    call(client, admin, "PUT", "/admin/policies/hold_minutes", {"value": "x"})
    assert [r for r in audit_rows(db) if r.action.startswith("admin.")] == []
    with db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM branches")).scalar_one() == 0


def test_stf20_prices_are_versioned_and_a_cleared_override_is_recorded(client, db, admin, priced):
    service_id, doctor_id = priced.service["id"], priced.doctor["id"]
    call(client, admin, "PATCH", f"/admin/services/{service_id}", {"price": "550.00"})
    call(client, admin, "PATCH", f"/admin/services/{service_id}", {"price": "600.00"})
    override = f"/admin/doctors/{doctor_id}/services/{service_id}"
    call(client, admin, "PUT", override, {"price_override": "900.00"})
    call(client, admin, "PUT", override, {"price_override": None})

    def history(for_doctor: bool):
        with db.connect() as conn:
            return [
                (r.version, None if r.price is None else str(r.price), r.changed_by)
                for r in conn.execute(
                    text(
                        "SELECT version, price, changed_by FROM price_versions "
                        "WHERE service_id = :s AND doctor_id IS "
                        + ("NOT NULL" if for_doctor else "NULL")
                        + " ORDER BY version"
                    ),
                    {"s": service_id},
                )
            ]

    # Version 1 is the price at creation, recorded by the admin who created the service.
    assert history(False) == [
        (1, "500.00", admin.user.id),
        (2, "550.00", admin.user.id),
        (3, "600.00", admin.user.id),
    ]
    assert history(True) == [(1, "900.00", admin.user.id), (2, None, admin.user.id)]
    listed = ok(call(client, admin, "GET", "/admin/services"))["services"]
    assert listed[0]["price_version"] == 3


def test_stf20_a_price_that_existed_before_any_admin_change_becomes_version_one(
    client, seeded_db, admin
):
    with seeded_db.connect() as conn:
        service_id = conn.execute(text("SELECT id FROM services ORDER BY id LIMIT 1")).scalar_one()
    ok(call(client, admin, "PATCH", f"/admin/services/{service_id}", {"price": "999.00"}))
    with seeded_db.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT version, price, changed_by FROM price_versions "
                "WHERE service_id = :s ORDER BY version"
            ),
            {"s": service_id},
        ).all()
    assert [(r.version, str(r.price)) for r in rows] == [(1, "500.00"), (2, "999.00")]
    assert (rows[0].changed_by, rows[1].changed_by) == (None, admin.user.id)


def test_a_price_change_that_does_not_change_the_price_is_not_a_new_version(
    client, db, admin, priced
):
    path = f"/admin/services/{priced.service['id']}"
    ok(
        call(
            client, admin, "PATCH", path, {"price": "500.00", "prep_instructions": "Bring reports"}
        )
    )
    with db.connect() as conn:
        count = conn.execute(text("SELECT count(*) FROM price_versions")).scalar_one()
    assert count == 1  # only the price at creation


# ---- accounts and TOTP enrolment ----


def new_user(client, admin, **overrides):
    body = {
        "role": "admin",
        "email": "new.admin@example.invalid",
        "password": PASSWORD,
        **overrides,
    }
    return call(client, admin, "POST", "/admin/users", body)


def test_a_new_staff_member_can_sign_in_with_the_totp_secret_they_were_given(
    client, admin, clock, base
):
    branch = create_branch(client, admin)
    created = ok(
        new_user(client, admin, role="staff", email="desk@example.invalid", branch_id=branch["id"]),
        201,
    )
    assert created["provisioning_uri"].startswith("otpauth://totp/")
    assert created["totp_secret"] in created["provisioning_uri"]
    login_response = client.post(
        "/staff/auth/login",
        json={
            "email": "desk@example.invalid",
            "password": PASSWORD,
            "totp_code": code_at(created["totp_secret"], clock.now()),
        },
    )
    body = ok(login_response)
    assert (body["role"], body["branch_id"]) == ("staff", branch["id"])


def test_a_new_admin_can_sign_in(client, admin, clock):
    created = ok(new_user(client, admin), 201)
    assert created["branch_id"] is None
    response = client.post(
        "/staff/auth/login",
        json={
            "email": "new.admin@example.invalid",
            "password": PASSWORD,
            "totp_code": code_at(created["totp_secret"], clock.now()),
        },
    )
    assert ok(response)["role"] == "admin"


def test_the_totp_secret_is_shown_once_and_never_listed(client, db, admin):
    created = ok(new_user(client, admin), 201)
    listing = call(client, admin, "GET", "/admin/users")
    users = ok(listing)["users"]
    assert {u["email"] for u in users} == {admin.user.email, "new.admin@example.invalid"}
    for leaked in (created["totp_secret"], "password_hash", "mfa_secret", "scrypt$"):
        assert leaked not in listing.text
    with db.connect() as conn:
        stored = conn.execute(
            text("SELECT mfa_secret FROM users WHERE id = :i"), {"i": created["user_id"]}
        ).scalar_one()
    assert created["totp_secret"] not in stored  # encrypted at rest


def test_stf22_a_second_account_covers_a_second_branch(client, admin):
    first, second = create_branch(client, admin), create_branch(client, admin, name="Other Branch")
    one = ok(
        new_user(client, admin, role="staff", email="one@example.invalid", branch_id=first["id"]),
        201,
    )
    two = ok(
        new_user(client, admin, role="staff", email="two@example.invalid", branch_id=second["id"]),
        201,
    )
    assert (one["branch_id"], two["branch_id"]) == (first["id"], second["id"])
    assert one["user_id"] != two["user_id"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"role": "staff"},  # a staff account needs a branch
        {"role": "admin", "branch_id": 1},  # an admin has no branch
        {"role": "doctor"},  # no doctor login in v1
        {"role": "patient"},
        {"role": "privacy_officer"},  # a named account set up outside this screen
        {"password": "short"},
        {"email": "not-an-email"},
    ],
)
def test_account_creation_follows_the_auth_rules(client, db, admin, overrides):
    response = new_user(client, admin, **overrides)
    assert response.status_code == 422, response.text
    with db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM users")).scalar_one() == 1


def test_an_unknown_branch_or_a_taken_email_is_refused(client, admin):
    assert new_user(client, admin, role="staff", branch_id=9999).status_code == 404
    ok(new_user(client, admin), 201)
    assert new_user(client, admin).status_code == 409
    assert new_user(client, admin, email="NEW.ADMIN@example.invalid").status_code == 409


def test_account_creation_is_audited_without_credentials_or_addresses(client, db, admin):
    created = ok(new_user(client, admin, name="Sample Person"), 201)
    (entry,) = audit_for(db, "admin.user.create")
    assert entry.actor == f"user:{admin.user.id}"
    assert entry.entity_id == str(created["user_id"])
    assert entry.after == {"role": "admin", "branch_id": None}
    blob = str(entry.after) + str(entry.before)
    for secret in (created["totp_secret"], PASSWORD, "example.invalid", "Sample Person"):
        assert secret not in blob


# ---- the admin role stays a configuration role ----


def test_the_admin_routes_return_no_patient_data(client, db, admin, priced):
    with db.begin() as conn:
        account, profile = make_account(conn)
        make_appointment(
            conn,
            account_id=account,
            profile_id=profile,
            start_at=datetime(2026, 3, 3, 4, 0, tzinfo=IST),
            doctor_id=priced.doctor["id"],
            service_id=priced.service["id"],
            branch_id=priced.branch["id"],
        )
    for path in (
        "/admin/branches",
        "/admin/services",
        "/admin/policies",
        "/admin/users",
        "/admin/shifts",
    ):
        response = call(client, admin, "GET", path)
        assert response.status_code == 200
        assert "Test Patient" not in response.text
        assert "+910000000001" not in response.text


def test_existing_clinic_data_is_untouched_by_a_failed_change(client, seeded_db, admin):
    with seeded_db.connect() as conn:
        before = conn.execute(text("SELECT count(*) FROM branches")).scalar_one()
    call(client, admin, "POST", "/admin/branches", {**NEW_BRANCH, "name": "Riverside Branch"})
    with seeded_db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM branches")).scalar_one() == before
