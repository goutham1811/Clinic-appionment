"""Issue 185: an admin moves a doctor to another specialty with PATCH /admin/doctors/{doctor_id}
(story 134).

The change is refused while the doctor has confirmed appointments that have not ended for services
of the old specialty, and while they are still assigned services of it (with or without a price of
their own), so a doctor never silently offers a service outside their specialty. It is audited
with before and after (STF-20). Admin role only. Names and times are invented.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from tests.factories import make_account, make_appointment, make_service, make_specialty
from tests.staff_helpers import audit_rows, bearer, login, make_staff
from tests.test_admin_config import call, create_shift, new_clinic, ok

# The test clock starts at 2026-03-02 03:30 UTC.
UPCOMING = datetime(2026, 3, 3, 4, 0, tzinfo=UTC)
IN_PROGRESS = datetime(2026, 3, 2, 3, 15, tzinfo=UTC)  # 30 minutes: ends at 03:45
PAST = datetime(2026, 3, 1, 4, 0, tzinfo=UTC)


@pytest.fixture
def admin(client, db, settings, clock):
    user = make_staff(db, settings, role="admin")
    return SimpleNamespace(user=user, headers=bearer(login(client, clock, user)))


@pytest.fixture
def clinic(client, db, admin):
    """A doctor of the old specialty who offers one service of it, and a specialty to move to."""
    with db.begin() as conn:
        old = make_specialty(conn, "General")
        new = make_specialty(conn, "Dermatology")
    made = new_clinic(client, admin, SimpleNamespace(specialty=old))
    doctor_id = made.doctor["id"]
    return SimpleNamespace(
        db=db,
        old=old,
        new=new,
        branch=made.branch,
        service=made.service,
        doctor=made.doctor,
        url=f"/admin/doctors/{doctor_id}",
        service_url=f"/admin/doctors/{doctor_id}/services/{made.service['id']}",
    )


@pytest.fixture
def free(client, admin, clinic):
    """The same clinic once the doctor no longer offers the old specialty's service."""
    ok(call(client, admin, "DELETE", clinic.service_url))
    return clinic


def book(clinic, start_at=UPCOMING, status="confirmed", service_id=None) -> int:
    with clinic.db.begin() as conn:
        account_id, profile_id = make_account(conn)
        return make_appointment(
            conn,
            account_id=account_id,
            profile_id=profile_id,
            doctor_id=clinic.doctor["id"],
            service_id=service_id or clinic.service["id"],
            branch_id=clinic.branch["id"],
            start_at=start_at,
            status=status,
        )


def move(client, admin, clinic, **others):
    return call(client, admin, "PATCH", clinic.url, {"specialty_id": clinic.new, **others})


def details(client, admin, clinic) -> dict:
    return ok(call(client, admin, "GET", clinic.url))


def refused(response, code) -> dict:
    assert response.status_code == 409, response.text
    body = response.json()["detail"]
    assert body["code"] == code
    return body


def updates(clinic):
    return audit_rows(clinic.db, "admin.doctor.update")


def test_a_specialty_change_is_refused_to_unauthenticated_and_other_roles(
    client, db, settings, clock, admin, free
):
    body = {"specialty_id": free.new}
    assert client.patch(free.url, json=body).status_code == 401
    for role in ("staff", "privacy_officer"):
        user = make_staff(db, settings, role=role)
        headers = bearer(login(client, clock, user))
        assert client.patch(free.url, json=body, headers=headers).status_code == 403
    assert details(client, admin, free)["specialty_id"] == free.old
    assert updates(free) == []


def test_an_unknown_specialty_is_not_found_in_the_shape_a_create_uses(client, admin, clinic):
    # Not found comes before the conflicts: this doctor still offers the old specialty's service.
    response = call(client, admin, "PATCH", clinic.url, {"specialty_id": 999999})
    created = call(
        client,
        admin,
        "POST",
        "/admin/doctors",
        {
            "branch_id": clinic.branch["id"],
            "specialty_id": 999999,
            "shift_id": clinic.doctor["shift_id"],
            "display_name": "Dr. Second Sample",
        },
    )
    assert (response.status_code, created.status_code) == (404, 404)
    assert response.json() == created.json()
    assert details(client, admin, clinic)["specialty_id"] == clinic.old
    assert updates(clinic) == []


def test_a_null_specialty_is_refused(client, admin, free):
    assert call(client, admin, "PATCH", free.url, {"specialty_id": None}).status_code == 422


def test_the_same_specialty_is_a_no_op_even_with_services_and_appointments(client, admin, clinic):
    book(clinic)
    before = details(client, admin, clinic)
    response = call(client, admin, "PATCH", clinic.url, {"specialty_id": clinic.old})
    assert ok(response) == clinic.doctor
    assert details(client, admin, clinic) == before
    assert updates(clinic) == []


@pytest.mark.parametrize("override", [None, "900.00"])
def test_assigned_services_of_the_old_specialty_refuse_the_change_and_are_named(
    client, admin, clinic, override
):
    ok(call(client, admin, "PUT", clinic.service_url, {"price_override": override}))
    before = details(client, admin, clinic)

    body = refused(move(client, admin, clinic), "specialty_services_assigned")

    assert body["services"] == [
        {
            "service_id": clinic.service["id"],
            "name": clinic.service["name"],
            "price_override": override,
        }
    ]
    assert details(client, admin, clinic) == before
    assert updates(clinic) == []

    ok(call(client, admin, "DELETE", clinic.service_url))
    assert ok(move(client, admin, clinic))["specialty_id"] == clinic.new


def test_an_assigned_service_that_is_off_sale_still_refuses_the_change(client, admin, clinic):
    path = f"/admin/services/{clinic.service['id']}"
    ok(call(client, admin, "PATCH", path, {"active": False}))
    refused(move(client, admin, clinic), "specialty_services_assigned")


def test_a_service_of_the_new_specialty_does_not_refuse_the_change(client, admin, free):
    with free.db.begin() as conn:
        service_id = make_service(conn, free.new, name="Skin check")
    path = f"{free.url}/services/{service_id}"
    ok(call(client, admin, "PUT", path, {"price_override": "700.00"}))
    book(free, service_id=service_id)

    assert ok(move(client, admin, free))["specialty_id"] == free.new
    (service,) = details(client, admin, free)["services"]
    assert (service["service_id"], service["price_override"]) == (service_id, "700.00")


@pytest.mark.parametrize("start_at", [UPCOMING, IN_PROGRESS])
def test_a_confirmed_appointment_that_has_not_ended_refuses_the_change(
    client, admin, free, start_at
):
    # Booked for a service the doctor no longer offers: the appointment alone refuses the change.
    book(free, start_at)
    body = refused(move(client, admin, free), "has_upcoming_appointments")
    assert body["upcoming_appointments"] == 1
    assert details(client, admin, free)["specialty_id"] == free.old
    assert updates(free) == []


def test_appointments_are_reported_before_services_because_they_block_unassigning(
    client, admin, clinic
):
    book(clinic)
    refused(move(client, admin, clinic), "has_upcoming_appointments")


@pytest.mark.parametrize(
    ("start_at", "status"), [(PAST, "confirmed"), (PAST, "completed"), (UPCOMING, "cancelled")]
)
def test_a_past_or_cancelled_appointment_does_not_refuse_the_change(
    client, admin, free, start_at, status
):
    book(free, start_at, status)
    assert ok(move(client, admin, free))["specialty_id"] == free.new


def test_another_doctors_services_and_appointments_do_not_refuse_the_change(client, admin, clinic):
    second = ok(
        call(
            client,
            admin,
            "POST",
            "/admin/doctors",
            {
                "branch_id": clinic.branch["id"],
                "specialty_id": clinic.old,
                "shift_id": clinic.doctor["shift_id"],
                "display_name": "Dr. Second Sample",
            },
        ),
        201,
    )
    book(clinic)
    path = f"/admin/doctors/{second['id']}"
    moved = ok(call(client, admin, "PATCH", path, {"specialty_id": clinic.new}))
    assert moved == {**second, "specialty_id": clinic.new}


def test_a_specialty_change_is_saved_and_audited_with_before_and_after_only(client, admin, free):
    book(free, status="cancelled")

    body = ok(move(client, admin, free))

    assert body == {**free.doctor, "specialty_id": free.new}
    assert details(client, admin, free)["specialty_id"] == free.new
    (entry,) = updates(free)
    assert entry.actor == f"user:{admin.user.id}"
    assert (entry.entity, entry.entity_id) == ("doctor", str(free.doctor["id"]))
    # Exactly these keys, so nothing about a patient can be in the entry.
    assert entry.before == {"specialty_id": free.old}
    assert entry.after == {"specialty_id": free.new}
    page = ok(call(client, admin, "GET", "/admin/audit?action=admin.doctor.update"))
    (shown,) = page["entries"]
    assert (shown["before"], shown["after"]) == (entry.before, entry.after)


def test_the_refusals_hold_no_patient_data(client, admin, clinic):
    appointment = book(clinic)
    with clinic.db.connect() as conn:
        patient = conn.execute(
            text(
                "SELECT p.name, pa.phone FROM appointments a "
                "JOIN patient_profiles p ON p.id = a.profile_id "
                "JOIN patient_accounts pa ON pa.id = a.account_id WHERE a.id = :i"
            ),
            {"i": appointment},
        ).one()
    booked = move(client, admin, clinic)
    body = refused(booked, "has_upcoming_appointments")
    assert set(body) == {"code", "message", "upcoming_appointments"}
    with clinic.db.begin() as conn:
        conn.execute(text("UPDATE appointments SET status = 'cancelled'"))
    assigned = move(client, admin, clinic)
    body = refused(assigned, "specialty_services_assigned")
    assert set(body) == {"code", "message", "services"}
    for response in (booked, assigned):
        assert not any(value in response.text for value in (patient.name, patient.phone))


def test_a_refused_specialty_change_leaves_the_other_fields_unchanged(client, admin, clinic):
    shift = create_shift(client, admin, "Evening", "14:00", "22:00")
    before = details(client, admin, clinic)
    response = move(client, admin, clinic, display_name="Dr. Other Name", shift_id=shift["id"])
    refused(response, "specialty_services_assigned")
    assert details(client, admin, clinic) == before
    assert updates(clinic) == []


def test_every_field_patches_together_in_one_audit_entry(client, admin, free):
    shift = create_shift(client, admin, "Evening", "14:00", "22:00")
    others = {
        "display_name": "Dr. Renamed",
        "bio": "Updated invented biography.",
        "active": False,
        "shift_id": shift["id"],
    }
    body = ok(move(client, admin, free, **others))
    assert body == {**free.doctor, **others, "specialty_id": free.new}
    (entry,) = updates(free)
    assert entry.after == {**others, "specialty_id": free.new}
    assert entry.before == {k: free.doctor[k] for k in entry.after}


def test_the_other_fields_still_patch_without_touching_the_specialty(client, admin, clinic):
    book(clinic)
    body = ok(call(client, admin, "PATCH", clinic.url, {"display_name": "Dr. Renamed"}))
    assert body == {**clinic.doctor, "display_name": "Dr. Renamed"}
    (entry,) = updates(clinic)
    assert entry.after == {"display_name": "Dr. Renamed"}
