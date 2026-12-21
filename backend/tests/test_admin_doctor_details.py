"""Issue 176: GET /admin/doctors/{doctor_id}, a doctor's working days and assigned services.

Configuration data only: no patient, profile, appointment or message data. Admin role only.
Names and amounts are invented.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from tests.factories import make_account, make_appointment, make_specialty
from tests.staff_helpers import audit_rows, bearer, login, make_staff

BRANCH = {
    "name": "Lakeside Branch",
    "address": "3 Sample Lane, Exampleville",
    "phone": "+91 00000 00003",
    "emergency_contact": "+91 00000 00103",
    "timezone": "Asia/Kolkata",
    "staffed_hours": {"days": "daily", "from": "08:00", "to": "20:00"},
}
DETAIL_KEYS = {
    "id",
    "branch_id",
    "specialty_id",
    "shift_id",
    "display_name",
    "bio",
    "active",
    "working_hours",
    "services",
}
LIST_KEYS = {"id", "branch_id", "specialty_id", "shift_id", "display_name", "bio", "active"}


@pytest.fixture
def admin(client, db, settings, clock):
    user = make_staff(db, settings, role="admin")
    return SimpleNamespace(user=user, headers=bearer(login(client, clock, user)))


@pytest.fixture
def base(db):
    with db.begin() as conn:
        return SimpleNamespace(specialty=make_specialty(conn, "General"))


def call(client, admin, method, path, json=None):
    return client.request(method, path, json=json, headers=admin.headers)


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def create_shift(client, admin, name="Overnight", start="22:00", end="06:00") -> dict:
    body = {"name": name, "start_time": start, "end_time": end}
    return ok(call(client, admin, "POST", "/admin/shifts", body), 201)


def create_service(client, admin, base, name="General consultation", price="500.00") -> dict:
    body = {
        "name": name,
        "specialty_id": base.specialty,
        "appointment_type": "consultation",
        "duration_min": 30,
        "price": price,
    }
    return ok(call(client, admin, "POST", "/admin/services", body), 201)


@pytest.fixture
def clinic(client, admin, base):
    branch = ok(call(client, admin, "POST", "/admin/branches", BRANCH), 201)
    shift = create_shift(client, admin)
    service = create_service(client, admin, base)
    body = {
        "branch_id": branch["id"],
        "specialty_id": base.specialty,
        "shift_id": shift["id"],
        "display_name": "Dr. Sample Person",
        "bio": "Invented biography.",
        "service_ids": [service["id"]],
        "weekdays": [0, 2, 4],
    }
    doctor = ok(call(client, admin, "POST", "/admin/doctors", body), 201)
    return SimpleNamespace(branch=branch, shift=shift, service=service, doctor=doctor)


def details(client, admin, doctor_id) -> dict:
    return ok(call(client, admin, "GET", f"/admin/doctors/{doctor_id}"))


def test_the_route_refuses_unauthenticated_and_other_roles(client, db, settings, clock):
    assert client.get("/admin/doctors/1").status_code == 401
    for role in ("staff", "privacy_officer"):
        user = make_staff(db, settings, role=role)
        headers = bearer(login(client, clock, user))
        assert client.get("/admin/doctors/1", headers=headers).status_code == 403


def test_an_unknown_doctor_is_not_found_in_the_usual_shape(client, admin):
    response = call(client, admin, "GET", "/admin/doctors/999999")
    other = call(client, admin, "PATCH", "/admin/doctors/999999", {"bio": "x"})
    assert response.status_code == 404
    assert response.json() == other.json()
    assert response.json()["detail"]["code"] == "not_found"


def test_details_after_create_list_working_days_and_the_service(client, admin, clinic):
    got = details(client, admin, clinic.doctor["id"])
    assert set(got) == DETAIL_KEYS
    assert {k: got[k] for k in LIST_KEYS} == clinic.doctor
    # The same weekdays and branch-local times create_doctor stored from the overnight shift.
    assert got["working_hours"] == [
        {"weekday": day, "start_time": "22:00", "end_time": "06:00"} for day in (0, 2, 4)
    ]
    assert got["services"] == [
        {
            "service_id": clinic.service["id"],
            "name": "General consultation",
            "price": "500.00",
            "price_override": None,
        }
    ]


def test_working_days_match_what_create_doctor_stored(client, db, admin, clinic):
    got = details(client, admin, clinic.doctor["id"])
    with db.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT weekday, start_time, end_time FROM working_hours "
                "WHERE doctor_id = :d ORDER BY weekday"
            ),
            {"d": clinic.doctor["id"]},
        ).all()
    stored = [
        {
            "weekday": r.weekday,
            "start_time": r.start_time.strftime("%H:%M"),
            "end_time": r.end_time.strftime("%H:%M"),
        }
        for r in rows
    ]
    assert got["working_hours"] == stored


def test_details_follow_assign_override_clear_and_unassign(client, admin, base, clinic):
    doctor_id = clinic.doctor["id"]
    second = create_service(client, admin, base, name="Follow-up visit", price="300.00")
    link = f"/admin/doctors/{doctor_id}/services/{second['id']}"

    ok(call(client, admin, "PUT", link, {"price_override": None}))
    got = details(client, admin, doctor_id)
    assert [s["name"] for s in got["services"]] == ["Follow-up visit", "General consultation"]
    assert got["services"][0] == {
        "service_id": second["id"],
        "name": "Follow-up visit",
        "price": "300.00",
        "price_override": None,
    }

    ok(call(client, admin, "PUT", link, {"price_override": "250.50"}))
    entry = details(client, admin, doctor_id)["services"][0]
    assert (entry["price"], entry["price_override"]) == ("300.00", "250.50")

    ok(call(client, admin, "PUT", link, {"price_override": None}))
    assert details(client, admin, doctor_id)["services"][0]["price_override"] is None

    ok(call(client, admin, "DELETE", link))
    got = details(client, admin, doctor_id)
    assert [s["service_id"] for s in got["services"]] == [clinic.service["id"]]


def test_the_service_price_shown_is_the_current_one(client, admin, clinic):
    ok(call(client, admin, "PATCH", f"/admin/services/{clinic.service['id']}", {"price": "650.00"}))
    got = details(client, admin, clinic.doctor["id"])
    assert got["services"][0]["price"] == "650.00"


def test_details_hold_no_patient_data(client, db, admin, clinic):
    with db.begin() as conn:
        account_id, profile_id = make_account(conn)
        make_appointment(
            conn,
            account_id=account_id,
            profile_id=profile_id,
            doctor_id=clinic.doctor["id"],
            service_id=clinic.service["id"],
            start_at=datetime(2026, 3, 9, 20, 30, tzinfo=UTC),
        )
    response = call(client, admin, "GET", f"/admin/doctors/{clinic.doctor['id']}")
    body = response.json()
    assert set(body) == DETAIL_KEYS
    for service in body["services"]:
        assert set(service) == {"service_id", "name", "price", "price_override"}
    for entry in body["working_hours"]:
        assert set(entry) == {"weekday", "start_time", "end_time"}
    forbidden = ("patient", "profile", "appointment", "account", "phone", "message")
    assert not [key for key in body if any(word in key for word in forbidden)]
    assert "Test Patient" not in response.text and "+910000000001" not in response.text


def test_reading_details_writes_nothing(client, db, admin, clinic):
    def snapshot():
        with db.connect() as conn:
            return [
                conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                for table in ("audit_log", "doctors", "doctor_services", "working_hours")
            ]

    audits = len(audit_rows(db))
    before = snapshot()
    for _ in range(2):
        details(client, admin, clinic.doctor["id"])
    assert snapshot() == before
    assert len(audit_rows(db)) == audits


def test_the_doctor_list_response_keeps_its_keys(client, admin, clinic):
    listed = ok(call(client, admin, "GET", "/admin/doctors"))
    assert set(listed) == {"doctors"}
    (doctor,) = listed["doctors"]
    assert set(doctor) == LIST_KEYS
