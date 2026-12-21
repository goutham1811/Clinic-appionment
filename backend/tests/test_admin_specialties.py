"""Issue 180: GET /admin/specialties, each specialty's id and name for the admin pages.

Configuration data only: no patient, profile, appointment or message data. Admin role only.
Names are invented.
"""

from datetime import UTC, datetime, time
from types import SimpleNamespace

import pytest
from sqlalchemy import text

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
from tests.staff_helpers import audit_rows, bearer, login, make_staff

ROW_KEYS = {"id", "name"}
BRANCH = {
    "name": "Hillside Branch",
    "address": "5 Sample Lane, Exampleville",
    "phone": "+91 00000 00005",
    "emergency_contact": "+91 00000 00105",
    "timezone": "Asia/Kolkata",
    "staffed_hours": {"days": "daily", "from": "08:00", "to": "20:00"},
}


@pytest.fixture
def admin(client, db, settings, clock):
    user = make_staff(db, settings, role="admin")
    return SimpleNamespace(user=user, headers=bearer(login(client, clock, user)))


def call(client, admin, method, path, json=None):
    return client.request(method, path, json=json, headers=admin.headers)


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def specialties(client, admin) -> list[dict]:
    body = ok(call(client, admin, "GET", "/admin/specialties"))
    assert set(body) == {"specialties"}
    return body["specialties"]


def test_the_route_refuses_unauthenticated_and_other_roles(client, db, settings, clock, sms):
    assert client.get("/admin/specialties").status_code == 401
    made_up = {"Authorization": "Bearer not-a-real-session-token"}
    assert client.get("/admin/specialties", headers=made_up).status_code == 401
    # A signed-in patient holds no staff session, so the staff guard treats them as signed out.
    patient = patient_bearer(patient_login(client, sms, phone(180)))
    assert client.get("/admin/specialties", headers=patient).status_code == 401
    for role in ("staff", "privacy_officer"):
        user = make_staff(db, settings, role=role)
        headers = bearer(login(client, clock, user))
        assert client.get("/admin/specialties", headers=headers).status_code == 403


def test_an_empty_table_lists_nothing(client, admin):
    assert specialties(client, admin) == []


def test_the_list_holds_each_specialty_id_and_name_ordered_by_name(client, db, admin):
    with db.begin() as conn:
        paediatrics = make_specialty(conn, "Paediatrics")
        cardiology = make_specialty(conn, "Cardiology")
        general = make_specialty(conn, "General")
    got = specialties(client, admin)
    assert got == [
        {"id": cardiology, "name": "Cardiology"},
        {"id": general, "name": "General"},
        {"id": paediatrics, "name": "Paediatrics"},
    ]
    for row in got:
        assert set(row) == ROW_KEYS


def test_the_list_holds_no_patient_data(client, db, admin):
    with db.begin() as conn:
        specialty = make_specialty(conn, "General")
        account_id, profile_id = make_account(conn)
        service = make_service(conn, specialty)
        doctor = make_doctor(
            conn,
            branch_id=make_branch(conn),
            specialty_id=specialty,
            shift_id=make_shift(conn, "Morning", time(6, 0), time(14, 0)),
            service_ids=[service],
        )
        make_appointment(
            conn,
            account_id=account_id,
            profile_id=profile_id,
            doctor_id=doctor,
            service_id=service,
            start_at=datetime(2026, 3, 9, 20, 30, tzinfo=UTC),
        )
    response = call(client, admin, "GET", "/admin/specialties")
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"specialties"}
    assert body["specialties"] == [{"id": specialty, "name": "General"}]
    forbidden = ("patient", "profile", "appointment", "account", "phone", "message")
    for row in body["specialties"]:
        assert set(row) == ROW_KEYS
        assert not [key for key in row if any(word in key for word in forbidden)]
    assert "Test Patient" not in response.text and "+910000000001" not in response.text


def test_reading_the_list_writes_nothing(client, db, admin):
    with db.begin() as conn:
        make_specialty(conn, "General")

    def snapshot():
        with db.connect() as conn:
            return [
                conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                for table in ("audit_log", "specialties")
            ]

    audits = len(audit_rows(db))
    before = snapshot()
    for _ in range(2):
        specialties(client, admin)
    assert snapshot() == before
    assert len(audit_rows(db)) == audits


def test_a_listed_id_is_accepted_by_service_and_doctor_creation(client, db, admin):
    with db.begin() as conn:
        make_specialty(conn, "Dermatology")
    (listed,) = specialties(client, admin)

    service = ok(
        call(
            client,
            admin,
            "POST",
            "/admin/services",
            {
                "name": "Skin consultation",
                "specialty_id": listed["id"],
                "appointment_type": "consultation",
                "duration_min": 30,
                "price": "400.00",
            },
        ),
        201,
    )
    assert service["specialty_id"] == listed["id"]

    branch = ok(call(client, admin, "POST", "/admin/branches", BRANCH), 201)
    shift = ok(
        call(
            client,
            admin,
            "POST",
            "/admin/shifts",
            {"name": "Day", "start_time": "08:00", "end_time": "16:00"},
        ),
        201,
    )
    doctor = ok(
        call(
            client,
            admin,
            "POST",
            "/admin/doctors",
            {
                "branch_id": branch["id"],
                "specialty_id": listed["id"],
                "shift_id": shift["id"],
                "display_name": "Dr. Sample Person",
                "service_ids": [service["id"]],
                "weekdays": [0, 1],
            },
        ),
        201,
    )
    assert doctor["specialty_id"] == listed["id"]


def test_an_id_not_in_the_list_is_refused_by_service_creation(client, db, admin):
    with db.begin() as conn:
        make_specialty(conn, "General")
    missing = max(row["id"] for row in specialties(client, admin)) + 1
    response = call(
        client,
        admin,
        "POST",
        "/admin/services",
        {
            "name": "Phantom consultation",
            "specialty_id": missing,
            "appointment_type": "consultation",
            "duration_min": 30,
            "price": "100.00",
        },
    )
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"


def test_an_id_not_in_the_list_is_refused_by_doctor_creation(client, db, admin):
    with db.begin() as conn:
        listed_id = make_specialty(conn, "General")
        service = make_service(conn, listed_id)
    missing = max(row["id"] for row in specialties(client, admin)) + 1
    branch = ok(call(client, admin, "POST", "/admin/branches", BRANCH), 201)
    shift = ok(
        call(
            client,
            admin,
            "POST",
            "/admin/shifts",
            {"name": "Day", "start_time": "08:00", "end_time": "16:00"},
        ),
        201,
    )
    service_refusal = call(
        client,
        admin,
        "POST",
        "/admin/services",
        {
            "name": "Phantom consultation",
            "specialty_id": missing,
            "appointment_type": "consultation",
            "duration_min": 30,
            "price": "100.00",
        },
    )
    response = call(
        client,
        admin,
        "POST",
        "/admin/doctors",
        {
            "branch_id": branch["id"],
            "specialty_id": missing,
            "shift_id": shift["id"],
            "display_name": "Dr. Phantom Person",
            "service_ids": [service],
            "weekdays": [0, 1],
        },
    )
    assert response.status_code == 404, response.text
    assert response.json() == service_refusal.json()
    assert response.json()["detail"]["code"] == "not_found"
    listed = ok(call(client, admin, "GET", "/admin/doctors"))["doctors"]
    assert [d for d in listed if d["display_name"] == "Dr. Phantom Person"] == []
