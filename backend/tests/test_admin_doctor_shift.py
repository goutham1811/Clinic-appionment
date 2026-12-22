"""Issue 181: an admin moves a doctor to another shift with PATCH /admin/doctors/{doctor_id}.

The change reuses the staff portal's shift-change rule (STF-04, D9): it is refused with the
conflict list while confirmed appointments would be stranded, and it regenerates the doctor's
working hours from the new shift on the weekdays they work now. It is audited with before and
after (STF-20). Admin role only. Shifts are clinic-wide templates (plan section 5), so there is
no shift of another branch to refuse. Names and times are invented.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from tests.factories import make_account, make_appointment, make_specialty
from tests.staff_helpers import audit_rows, bearer, login, make_staff

BRANCH = {
    "name": "Riverside Branch",
    "address": "7 Sample Road, Exampleville",
    "phone": "+91 00000 00007",
    "emergency_contact": "+91 00000 00107",
    "timezone": "Asia/Kolkata",
    "staffed_hours": {"days": "daily", "from": "08:00", "to": "20:00"},
}
DOCTOR_KEYS = {"id", "branch_id", "specialty_id", "shift_id", "display_name", "bio", "active"}
WEEKDAYS = (0, 2, 4)
# 2026-03-09 20:30 UTC is Tuesday 02:00 IST: inside Monday's (weekday 0) overnight shift, which
# runs to 06:00, and outside a 06:00 to 14:00 morning shift.
OVERNIGHT_APPOINTMENT = datetime(2026, 3, 9, 20, 30, tzinfo=UTC)


@pytest.fixture
def admin(client, db, settings, clock):
    user = make_staff(db, settings, role="admin")
    return SimpleNamespace(user=user, headers=bearer(login(client, clock, user)))


def call(client, admin, method, path, json=None):
    return client.request(method, path, json=json, headers=admin.headers)


def ok(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def make_shift(client, admin, name, start, end) -> dict:
    body = {"name": name, "start_time": start, "end_time": end}
    return ok(call(client, admin, "POST", "/admin/shifts", body), 201)


@pytest.fixture
def clinic(client, db, admin):
    with db.begin() as conn:
        specialty = make_specialty(conn, "General")
    branch = ok(call(client, admin, "POST", "/admin/branches", BRANCH), 201)
    overnight = make_shift(client, admin, "Overnight", "22:00", "06:00")
    morning = make_shift(client, admin, "Morning", "06:00", "14:00")
    service = ok(
        call(
            client,
            admin,
            "POST",
            "/admin/services",
            {
                "name": "General consultation",
                "specialty_id": specialty,
                "appointment_type": "consultation",
                "duration_min": 30,
                "price": "500.00",
            },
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
                "specialty_id": specialty,
                "shift_id": overnight["id"],
                "display_name": "Dr. Sample Person",
                "bio": "Invented biography.",
                "service_ids": [service["id"]],
                "weekdays": list(WEEKDAYS),
            },
        ),
        201,
    )
    return SimpleNamespace(
        db=db,
        branch=branch,
        overnight=overnight,
        morning=morning,
        service=service,
        doctor=doctor,
        url=f"/admin/doctors/{doctor['id']}",
    )


def book(clinic, start_at=OVERNIGHT_APPOINTMENT, status="confirmed") -> int:
    with clinic.db.begin() as conn:
        account_id, profile_id = make_account(conn)
        return make_appointment(
            conn,
            account_id=account_id,
            profile_id=profile_id,
            doctor_id=clinic.doctor["id"],
            service_id=clinic.service["id"],
            branch_id=clinic.branch["id"],
            start_at=start_at,
            status=status,
        )


def hours(start, end):
    return [{"weekday": d, "start_time": start, "end_time": end} for d in WEEKDAYS]


def details(client, admin, clinic) -> dict:
    return ok(call(client, admin, "GET", clinic.url))


def shift_audits(clinic):
    return [r for r in audit_rows(clinic.db, "admin.doctor.update") if "shift_id" in r.after]


def test_a_shift_change_is_refused_to_unauthenticated_and_other_roles(
    client, db, settings, clock, clinic
):
    body = {"shift_id": clinic.morning["id"]}
    assert client.patch(clinic.url, json=body).status_code == 401
    for role in ("staff", "privacy_officer"):
        user = make_staff(db, settings, role=role)
        headers = bearer(login(client, clock, user))
        assert client.patch(clinic.url, json=body, headers=headers).status_code == 403
    with db.connect() as conn:
        assert (
            conn.execute(
                text("SELECT shift_id FROM doctors WHERE id = :d"), {"d": clinic.doctor["id"]}
            ).scalar_one()
            == clinic.overnight["id"]
        )


def test_an_unknown_shift_is_not_found_in_the_usual_shape(client, admin, clinic):
    response = call(client, admin, "PATCH", clinic.url, {"shift_id": 999999})
    other = call(client, admin, "PATCH", "/admin/shifts/999999", {"name": "x"})
    assert response.status_code == 404, response.text
    assert response.json()["detail"]["code"] == "not_found"
    assert set(response.json()["detail"]) == set(other.json()["detail"])
    assert details(client, admin, clinic)["shift_id"] == clinic.overnight["id"]
    assert shift_audits(clinic) == []


def test_a_null_shift_is_refused(client, admin, clinic):
    response = call(client, admin, "PATCH", clinic.url, {"shift_id": None})
    assert response.status_code == 422


def test_the_same_shift_is_a_no_op(client, admin, clinic):
    before = details(client, admin, clinic)
    response = call(client, admin, "PATCH", clinic.url, {"shift_id": clinic.overnight["id"]})
    assert ok(response) == clinic.doctor
    assert details(client, admin, clinic) == before
    assert audit_rows(clinic.db, "admin.doctor.update") == []


def test_a_shift_change_that_strands_a_confirmed_appointment_is_refused_with_the_conflicts(
    client, admin, clinic
):
    appointment = book(clinic)
    before = details(client, admin, clinic)

    response = call(client, admin, "PATCH", clinic.url, {"shift_id": clinic.morning["id"]})

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "appointment_conflicts"
    assert [c["appointment_id"] for c in detail["conflicts"]] == [appointment]
    # The same conflict entries the staff route lists: ids, doctor, service, times, status.
    assert set(detail["conflicts"][0]) == {
        "appointment_id",
        "doctor_id",
        "doctor_name",
        "service_id",
        "service_name",
        "start_at",
        "end_at",
        "label",
        "status",
        "created_via",
    }
    assert details(client, admin, clinic) == before
    assert shift_audits(clinic) == []


def test_a_refused_shift_change_leaves_the_other_fields_unchanged(client, admin, clinic):
    book(clinic)
    response = call(
        client,
        admin,
        "PATCH",
        clinic.url,
        {"shift_id": clinic.morning["id"], "display_name": "Dr. Other Name"},
    )
    assert response.status_code == 409
    got = details(client, admin, clinic)
    assert got["display_name"] == "Dr. Sample Person"
    assert got["shift_id"] == clinic.overnight["id"]
    assert got["working_hours"] == hours("22:00", "06:00")
    assert audit_rows(clinic.db, "admin.doctor.update") == []


def test_a_cancelled_appointment_does_not_block_the_change(client, admin, clinic):
    book(clinic, status="cancelled")
    response = call(client, admin, "PATCH", clinic.url, {"shift_id": clinic.morning["id"]})
    assert ok(response)["shift_id"] == clinic.morning["id"]


def test_a_shift_change_regenerates_working_hours_and_is_audited(client, admin, clinic):
    response = call(client, admin, "PATCH", clinic.url, {"shift_id": clinic.morning["id"]})

    body = ok(response)
    assert set(body) == DOCTOR_KEYS
    assert body == {**clinic.doctor, "shift_id": clinic.morning["id"]}
    got = details(client, admin, clinic)
    assert got["shift_id"] == clinic.morning["id"]
    # The same weekdays, now with the new shift's times, as POST /admin/doctors would store.
    assert got["working_hours"] == hours("06:00", "14:00")

    (entry,) = shift_audits(clinic)
    assert entry.actor == f"user:{admin.user.id}"
    assert entry.entity == "doctor"
    assert entry.entity_id == str(clinic.doctor["id"])
    assert entry.before["shift_id"] == clinic.overnight["id"]
    assert entry.after["shift_id"] == clinic.morning["id"]


def test_the_new_hours_match_a_doctor_created_on_that_shift(client, admin, clinic):
    ok(call(client, admin, "PATCH", clinic.url, {"shift_id": clinic.morning["id"]}))
    created = ok(
        call(
            client,
            admin,
            "POST",
            "/admin/doctors",
            {
                "branch_id": clinic.branch["id"],
                "specialty_id": clinic.doctor["specialty_id"],
                "shift_id": clinic.morning["id"],
                "display_name": "Dr. Second Sample",
                "weekdays": list(WEEKDAYS),
            },
        ),
        201,
    )
    fresh = ok(call(client, admin, "GET", f"/admin/doctors/{created['id']}"))
    assert details(client, admin, clinic)["working_hours"] == fresh["working_hours"]


def test_a_shift_change_and_other_fields_patch_together(client, admin, clinic):
    response = call(
        client,
        admin,
        "PATCH",
        clinic.url,
        {"shift_id": clinic.morning["id"], "bio": "Updated invented biography."},
    )
    body = ok(response)
    assert (body["shift_id"], body["bio"]) == (clinic.morning["id"], "Updated invented biography.")
    (entry,) = audit_rows(clinic.db, "admin.doctor.update")
    assert entry.before["shift_id"] == clinic.overnight["id"]
    assert entry.after == {"shift_id": clinic.morning["id"], "bio": "Updated invented biography."}


def test_the_old_fields_still_patch_without_touching_the_shift(client, admin, clinic):
    before = details(client, admin, clinic)
    body = ok(
        call(client, admin, "PATCH", clinic.url, {"display_name": "Dr. Renamed", "bio": None})
    )
    assert body == {**clinic.doctor, "display_name": "Dr. Renamed", "bio": None}
    got = details(client, admin, clinic)
    assert (got["shift_id"], got["working_hours"]) == (before["shift_id"], before["working_hours"])
    (entry,) = audit_rows(clinic.db, "admin.doctor.update")
    assert entry.after == {"display_name": "Dr. Renamed", "bio": None}


def test_the_shift_change_response_and_audit_hold_no_patient_data(client, admin, clinic):
    book(clinic, status="cancelled")
    body = ok(call(client, admin, "PATCH", clinic.url, {"shift_id": clinic.morning["id"]}))
    assert set(body) == DOCTOR_KEYS
    (entry,) = shift_audits(clinic)
    for side in (entry.before, entry.after):
        assert not {"account_id", "profile_id", "phone", "name"} & set(side)


def test_the_conflict_refusal_holds_no_patient_data(client, admin, clinic):
    appointment = book(clinic)
    with clinic.db.connect() as conn:
        patient = conn.execute(
            text(
                "SELECT a.account_id, a.profile_id, p.name, pa.phone FROM appointments a "
                "JOIN patient_profiles p ON p.id = a.profile_id "
                "JOIN patient_accounts pa ON pa.id = a.account_id WHERE a.id = :i"
            ),
            {"i": appointment},
        ).one()

    response = call(client, admin, "PATCH", clinic.url, {"shift_id": clinic.morning["id"]})

    assert response.status_code == 409
    (conflict,) = response.json()["detail"]["conflicts"]
    assert not {"account_id", "profile_id", "patient", "name", "phone"} & set(conflict)
    for value in (patient.name, patient.phone):
        assert value not in response.text


def test_an_inactive_doctor_can_be_moved_to_another_shift(client, admin, clinic):
    ok(call(client, admin, "PATCH", clinic.url, {"active": False}))

    body = ok(call(client, admin, "PATCH", clinic.url, {"shift_id": clinic.morning["id"]}))

    assert (body["active"], body["shift_id"]) == (False, clinic.morning["id"])
    assert details(client, admin, clinic)["working_hours"] == hours("06:00", "14:00")
    (entry,) = shift_audits(clinic)
    assert (entry.before, entry.after) == (
        {"shift_id": clinic.overnight["id"]},
        {"shift_id": clinic.morning["id"]},
    )


def test_a_doctor_with_no_working_hours_gets_the_new_shift_every_day(client, admin, clinic):
    with clinic.db.begin() as conn:
        conn.execute(
            text("DELETE FROM working_hours WHERE doctor_id = :d"), {"d": clinic.doctor["id"]}
        )

    ok(call(client, admin, "PATCH", clinic.url, {"shift_id": clinic.morning["id"]}))

    assert details(client, admin, clinic)["working_hours"] == [
        {"weekday": d, "start_time": "06:00", "end_time": "14:00"} for d in range(7)
    ]
