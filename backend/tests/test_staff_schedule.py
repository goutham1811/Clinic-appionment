"""Staff scheduling (plan sections 6, 9.7, 9.9, D9, D36; STF-01 to STF-07, STF-21, STF-22).

The clock starts at Monday 2026-03-02 09:00 IST. Staff are scoped to one branch. Names and
phones in these tests are invented; a staff response must never carry them.
"""

import json
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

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
from tests.staff_helpers import audit_rows, make_staff
from tests.staff_helpers import bearer as staff_bearer
from tests.staff_helpers import login as staff_login

IST = ZoneInfo("Asia/Kolkata")
WED = date(2026, 3, 4)
THU = date(2026, 3, 5)
PATIENT_PHONE = "+910000000777"
PATIENT_NAME = "Test Patient"  # the factory's profile name
CHAT_TEXT = "my chest hurts when I climb stairs"


def ist(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)


def window(day: date, start_hour: int, end_hour: int) -> dict:
    return {
        "start_at": ist(day, start_hour).isoformat(),
        "end_at": ist(day, end_hour).isoformat(),
        "reason": "Conference",
    }


@pytest.fixture
def clinic(db, settings, client, clock):
    """Two branches, a morning-shift doctor in each, a staff account per branch, and one
    confirmed appointment in branch A on Wednesday 10:00 IST."""
    with db.begin() as conn:
        specialty = make_specialty(conn)
        service = make_service(conn, specialty, duration_min=30)
        morning = make_shift(conn, "Morning", time(6, 0), time(14, 0))
        overnight = make_shift(conn, "Overnight", time(22, 0), time(6, 0))
        branch_a = make_branch(conn, "Branch A")
        branch_b = make_branch(conn, "Branch B")
        doctor_a = make_doctor(
            conn, branch_id=branch_a, specialty_id=specialty, shift_id=morning,
            service_ids=[service], name="Dr. A",
        )  # fmt: skip
        doctor_b = make_doctor(
            conn, branch_id=branch_b, specialty_id=specialty, shift_id=morning,
            service_ids=[service], name="Dr. B",
        )  # fmt: skip
        account, profile = make_account(conn, PATIENT_PHONE)
        conn.execute(
            text("UPDATE patient_accounts SET consent_flags = CAST(:f AS jsonb) WHERE id = :a"),
            {"f": '{"sms": true}', "a": account},
        )
        appointment = make_appointment(
            conn, account_id=account, profile_id=profile, start_at=ist(WED, 10),
            doctor_id=doctor_a, service_id=service, branch_id=branch_a,
        )  # fmt: skip
    staff_a = make_staff(db, settings, branch_id=branch_a)
    staff_b = make_staff(db, settings, branch_id=branch_b)
    return SimpleNamespace(
        db=db, specialty=specialty, service=service, morning=morning, overnight=overnight,
        branch_a=branch_a, branch_b=branch_b, doctor_a=doctor_a, doctor_b=doctor_b,
        account=account, profile=profile, appointment=appointment,
        a=staff_bearer(staff_login(client, clock, staff_a)),
        b=staff_bearer(staff_login(client, clock, staff_b)),
    )  # fmt: skip


def status_of(db, appointment_id: int) -> str:
    with db.connect() as conn:
        return conn.execute(
            text("SELECT status FROM appointments WHERE id = :i"), {"i": appointment_id}
        ).scalar_one()


def count(db, table: str) -> int:
    with db.connect() as conn:
        return conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()


def block(client, clinic, body: dict, headers=None, doctor_id=None):
    return client.post(
        f"/staff/doctors/{doctor_id or clinic.doctor_a}/time-off",
        json=body,
        headers=headers or clinic.a,
    )


def conflict_ids(response) -> list[int]:
    return [c["appointment_id"] for c in response.json()["detail"]["conflicts"]]


# ---------------------------------------------------------------------------------------------
# STF-01 to STF-03: time off (D9)
# ---------------------------------------------------------------------------------------------


def test_stf01_time_off_over_a_confirmed_appointment_is_refused_with_the_conflicts(client, clinic):
    response = block(client, clinic, window(WED, 9, 12))

    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == "appointment_conflicts"
    assert conflict_ids(response) == [clinic.appointment]
    [conflict] = detail["conflicts"]
    assert conflict["status"] == "confirmed"
    assert "Wednesday 4 March 2026" in conflict["label"]  # the full date, in branch time
    assert count(clinic.db, "time_off") == 0
    assert status_of(clinic.db, clinic.appointment) == "confirmed"


def test_stf01_a_cancelled_appointment_is_not_a_conflict(client, clinic):
    with clinic.db.begin() as conn:
        conn.execute(text("UPDATE appointments SET status = 'cancelled'"))

    assert block(client, clinic, window(WED, 9, 12)).status_code == 201


def test_stf02_staff_cancel_the_listed_appointment_patient_notified_then_retry_succeeds(
    client, clinic, sms
):
    assert block(client, clinic, window(WED, 9, 12)).status_code == 409
    assert sms.sent == []  # the refusal alone cancelled and sent nothing

    cancelled = client.post(f"/staff/appointments/{clinic.appointment}/cancel", headers=clinic.a)

    assert cancelled.status_code == 200, cancelled.text
    assert status_of(clinic.db, clinic.appointment) == "cancelled"
    [message] = sms.sent  # the patient is told
    assert message.to == PATIENT_PHONE
    assert "Dr. A" in message.body and "Wednesday 4 March 2026" in message.body
    [entry] = audit_rows(clinic.db, "appointment.cancelled_by_staff")
    assert entry.entity_id == str(clinic.appointment)
    assert block(client, clinic, window(WED, 9, 12)).status_code == 201
    assert count(clinic.db, "time_off") == 1


def test_stf02_staff_move_the_listed_appointment_then_retry_succeeds(client, clinic, sms):
    assert block(client, clinic, window(WED, 9, 12)).status_code == 409

    moved = client.post(
        f"/staff/appointments/{clinic.appointment}/move",
        json={"doctor_id": clinic.doctor_a, "start_at": ist(WED, 13).isoformat()},
        headers=clinic.a,
    )

    assert moved.status_code == 200, moved.text
    assert len(sms.sent) == 1  # the patient is told about the new time
    assert "Wednesday 4 March 2026" in sms.sent[0].body
    assert status_of(clinic.db, clinic.appointment) == "confirmed"
    assert block(client, clinic, window(WED, 9, 12)).status_code == 201


def move(client, clinic, start: datetime, headers=None):
    return client.post(
        f"/staff/appointments/{clinic.appointment}/move",
        json={"doctor_id": clinic.doctor_a, "start_at": start.isoformat()},
        headers=headers or clinic.a,
    )


def test_a_30_minute_appointment_can_move_15_minutes_on_the_same_doctor(client, clinic):
    """The appointment's own 10:00-10:30 slot must not block a move that overlaps it."""
    moved = move(client, clinic, ist(WED, 10, 15))

    assert moved.status_code == 200, moved.text
    with clinic.db.connect() as conn:
        start_at = conn.execute(
            text("SELECT start_at FROM appointments WHERE id = :i"), {"i": clinic.appointment}
        ).scalar_one()
    assert start_at == ist(WED, 10, 15)
    assert status_of(clinic.db, clinic.appointment) == "confirmed"


def test_a_move_onto_another_patients_overlapping_appointment_is_still_refused(client, clinic):
    other = walk_in(client, clinic)
    assert book(client, clinic, other, ist(WED, 10, 30)).status_code == 201

    moved = move(client, clinic, ist(WED, 10, 15))  # 10:15-10:45 overlaps the 10:30 booking

    assert moved.status_code == 409
    assert moved.json()["detail"]["code"] == "slot_unavailable"
    with clinic.db.connect() as conn:
        start_at = conn.execute(
            text("SELECT start_at FROM appointments WHERE id = :i"), {"i": clinic.appointment}
        ).scalar_one()
    assert start_at == ist(WED, 10)  # untouched


def test_stf02_staff_cancel_without_sms_consent_still_cancels_and_records_the_notice(
    client, clinic, sms
):
    with clinic.db.begin() as conn:
        conn.execute(text("UPDATE patient_accounts SET consent_flags = '{}'::jsonb"))

    response = client.post(f"/staff/appointments/{clinic.appointment}/cancel", headers=clinic.a)

    assert response.status_code == 200
    assert sms.sent == []
    assert response.json()["patient_notified"] is False


def test_stf02_cancelling_an_appointment_twice_is_refused(client, clinic):
    url = f"/staff/appointments/{clinic.appointment}/cancel"
    assert client.post(url, headers=clinic.a).status_code == 200
    assert client.post(url, headers=clinic.a).status_code == 409


def test_stf03_time_off_over_a_free_window_succeeds(client, clinic):
    response = block(client, clinic, window(THU, 9, 12))

    assert response.status_code == 201, response.text
    assert count(clinic.db, "time_off") == 1
    assert audit_rows(clinic.db, "time_off.created")


def test_stf03_a_window_that_ends_before_it_starts_is_refused(client, clinic):
    body = window(THU, 12, 9)
    assert block(client, clinic, body).status_code == 422


def test_time_off_can_be_listed_and_removed(client, clinic):
    created = block(client, clinic, window(THU, 9, 12)).json()
    listed = client.get(f"/staff/doctors/{clinic.doctor_a}/time-off", headers=clinic.a)
    assert [row["id"] for row in listed.json()["time_off"]] == [created["id"]]

    removed = client.delete(
        f"/staff/doctors/{clinic.doctor_a}/time-off/{created['id']}", headers=clinic.a
    )

    assert removed.status_code == 204
    assert count(clinic.db, "time_off") == 0
    assert audit_rows(clinic.db, "time_off.removed")


def test_time_off_lapses_a_live_hold_inside_the_window(client, clinic, clock):
    with clinic.db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO pending_actions (account_id, profile_id, type, doctor_id, "
                "service_id, start_at, end_at, status, expires_at, created_at) "
                "VALUES (:a, :p, 'booking', :d, :s, :st, :en, 'pending', :exp, :now)"
            ),
            {
                "a": clinic.account, "p": clinic.profile, "d": clinic.doctor_a,
                "s": clinic.service, "st": ist(THU, 10), "en": ist(THU, 10, 30),
                "exp": clock.now() + timedelta(minutes=5), "now": clock.now(),
            },
        )  # fmt: skip

    assert block(client, clinic, window(THU, 9, 12)).status_code == 201

    with clinic.db.connect() as conn:
        assert conn.execute(text("SELECT status FROM pending_actions")).scalar_one() == "expired"


def stage(clinic, clock, kind, start_hour, appointment_id=None):
    with clinic.db.begin() as conn:
        return conn.execute(
            text(
                "INSERT INTO pending_actions (account_id, profile_id, type, appointment_id, "
                "doctor_id, service_id, start_at, end_at, status, expires_at, created_at) "
                "VALUES (:a, :p, :k, :ap, :d, :s, :st, :en, 'pending', :exp, :now) RETURNING id"
            ),
            {
                "a": clinic.account, "p": clinic.profile, "k": kind, "ap": appointment_id,
                "d": clinic.doctor_a, "s": clinic.service, "st": ist(WED, start_hour, 30),
                "en": ist(WED, start_hour + 1), "exp": clock.now() + timedelta(minutes=5),
                "now": clock.now(),
            },
        ).scalar_one()  # fmt: skip


def pending_status(clinic, pending_id):
    with clinic.db.connect() as conn:
        return conn.execute(
            text("SELECT status FROM pending_actions WHERE id = :i"), {"i": pending_id}
        ).scalar_one()


def test_a_staff_move_voids_the_patients_staged_change_on_that_appointment(
    client, clinic, clock, sms
):
    staged = stage(clinic, clock, "reschedule", 15, appointment_id=clinic.appointment)

    moved = client.post(
        f"/staff/appointments/{clinic.appointment}/move",
        json={"doctor_id": clinic.doctor_a, "start_at": ist(WED, 13).isoformat()},
        headers=clinic.a,
    )

    assert moved.status_code == 200, moved.text
    assert pending_status(clinic, staged) == "expired"


@pytest.mark.parametrize(
    ("start_hour", "expected"),
    [(10, "pending"), (12, "expired")],  # 10:30 stays inside the new hours, 12:30 falls outside
)
def test_a_working_hours_change_lapses_only_the_holds_it_closes(
    client, clinic, clock, start_hour, expected
):
    # One pending action per account is the schema rule, so each case stages a single hold.
    held = stage(clinic, clock, "booking", start_hour)
    hours = [{"weekday": 2, "start_time": "06:00", "end_time": "11:00"}]

    response = client.put(
        f"/staff/doctors/{clinic.doctor_a}/working-hours", json={"hours": hours}, headers=clinic.a
    )

    assert response.status_code == 200, response.text
    assert pending_status(clinic, held) == expected


# ---------------------------------------------------------------------------------------------
# STF-04: shift and working-hours changes (D9)
# ---------------------------------------------------------------------------------------------


def shift_url(clinic, doctor_id=None):
    return f"/staff/doctors/{doctor_id or clinic.doctor_a}/shift"


def test_stf04_a_shift_change_with_confirmed_appointments_is_refused_with_the_conflicts(
    client, clinic
):
    response = client.put(shift_url(clinic), json={"shift_id": clinic.overnight}, headers=clinic.a)

    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "appointment_conflicts"
    assert conflict_ids(response) == [clinic.appointment]
    with clinic.db.connect() as conn:
        assert (
            conn.execute(
                text("SELECT shift_id FROM doctors WHERE id = :d"), {"d": clinic.doctor_a}
            ).scalar_one()
            == clinic.morning
        )
        assert conn.execute(
            text("SELECT DISTINCT start_time FROM working_hours WHERE doctor_id = :d"),
            {"d": clinic.doctor_a},
        ).scalars().all() == [time(6, 0)]  # fmt: skip


def test_stf04_a_shift_change_that_still_covers_the_appointment_succeeds(client, clinic):
    with clinic.db.begin() as conn:
        afternoon = make_shift(conn, "Late morning", time(9, 0), time(17, 0))

    response = client.put(shift_url(clinic), json={"shift_id": afternoon}, headers=clinic.a)

    assert response.status_code == 200, response.text
    with clinic.db.connect() as conn:
        assert conn.execute(
            text("SELECT DISTINCT start_time FROM working_hours WHERE doctor_id = :d"),
            {"d": clinic.doctor_a},
        ).scalars().all() == [time(9, 0)]  # fmt: skip
    assert audit_rows(clinic.db, "doctor.shift_changed")


def test_stf04_a_shift_change_with_no_appointments_in_the_way_succeeds(client, clinic):
    with clinic.db.begin() as conn:
        conn.execute(text("UPDATE appointments SET status = 'cancelled'"))

    response = client.put(shift_url(clinic), json={"shift_id": clinic.overnight}, headers=clinic.a)

    assert response.status_code == 200, response.text


def test_stf04_working_hours_edit_is_refused_while_an_appointment_would_be_stranded(client, clinic):
    # Wednesday is weekday 2. Take it off the pattern.
    hours = [{"weekday": d, "start_time": "06:00", "end_time": "14:00"} for d in range(7) if d != 2]

    response = client.put(
        f"/staff/doctors/{clinic.doctor_a}/working-hours", json={"hours": hours}, headers=clinic.a
    )

    assert response.status_code == 409
    assert conflict_ids(response) == [clinic.appointment]


def test_working_hours_edit_applies_when_nothing_is_stranded(client, clinic):
    hours = [{"weekday": d, "start_time": "06:00", "end_time": "14:00"} for d in (0, 1, 2, 3)]

    response = client.put(
        f"/staff/doctors/{clinic.doctor_a}/working-hours", json={"hours": hours}, headers=clinic.a
    )

    assert response.status_code == 200, response.text
    with clinic.db.connect() as conn:
        days = conn.execute(
            text("SELECT weekday FROM working_hours WHERE doctor_id = :d ORDER BY weekday"),
            {"d": clinic.doctor_a},
        ).scalars().all()  # fmt: skip
    assert days == [0, 1, 2, 3]


# ---------------------------------------------------------------------------------------------
# STF-05 and STF-22: one branch per staff account (D36)
# ---------------------------------------------------------------------------------------------


def test_stf05_another_branchs_front_desk_cannot_read_or_write_the_appointment(client, clinic):
    url = f"/staff/appointments/{clinic.appointment}"
    missing = client.get("/staff/appointments/999999", headers=clinic.b)

    refused = [
        client.get(url, headers=clinic.b),
        client.post(f"{url}/cancel", headers=clinic.b),
        client.post(f"{url}/no-show", headers=clinic.b),
        client.post(f"{url}/completed", headers=clinic.b),
        client.post(
            f"{url}/move",
            json={"doctor_id": clinic.doctor_b, "start_at": ist(THU, 10).isoformat()},
            headers=clinic.b,
        ),
    ]

    for response in refused:
        assert response.status_code == 404, response.text
        assert response.json() == missing.json()  # indistinguishable from a missing one
    assert status_of(clinic.db, clinic.appointment) == "confirmed"


def test_stf05_another_branchs_doctor_cannot_be_edited_or_booked(client, clinic):
    walk_in = client.post(
        "/staff/walk-ins", json={"name": "Walk In", "date_of_birth": "1990-01-01"}, headers=clinic.b
    ).json()

    responses = [
        block(client, clinic, window(THU, 9, 12), headers=clinic.b, doctor_id=clinic.doctor_a),
        client.put(shift_url(clinic), json={"shift_id": clinic.overnight}, headers=clinic.b),
        client.get(f"/staff/doctors/{clinic.doctor_a}/time-off", headers=clinic.b),
        client.post(
            "/staff/bookings",
            json={
                "account_id": walk_in["account_id"], "profile_id": walk_in["profile_id"],
                "doctor_id": clinic.doctor_a, "service_id": clinic.service,
                "start_at": ist(THU, 10).isoformat(),
            },
            headers=clinic.b,
        ),
    ]  # fmt: skip

    assert [r.status_code for r in responses] == [404, 404, 404, 404]
    assert count(clinic.db, "time_off") == 0


def test_stf22_each_account_sees_only_its_own_branch(client, clinic):
    params = {"date_from": WED.isoformat(), "date_to": THU.isoformat()}
    with clinic.db.begin() as conn:
        other = make_appointment(
            conn, account_id=clinic.account, profile_id=clinic.profile,
            start_at=ist(WED, 11), doctor_id=clinic.doctor_b, service_id=clinic.service,
            branch_id=clinic.branch_b,
        )  # fmt: skip

    a = client.get("/staff/calendar", params=params, headers=clinic.a).json()
    b = client.get("/staff/calendar", params=params, headers=clinic.b).json()

    assert [x["appointment_id"] for x in a["appointments"]] == [clinic.appointment]
    assert [x["appointment_id"] for x in b["appointments"]] == [other]
    assert [d["id"] for d in client.get("/staff/doctors", headers=clinic.a).json()["doctors"]] == [
        clinic.doctor_a
    ]
    assert [d["id"] for d in client.get("/staff/doctors", headers=clinic.b).json()["doctors"]] == [
        clinic.doctor_b
    ]


def test_stf22_a_staff_account_cannot_exist_without_a_branch(clinic):
    with pytest.raises(IntegrityError), clinic.db.begin() as conn:
        conn.execute(text("UPDATE users SET branch_id = NULL WHERE role = 'staff'"))


def test_admin_and_patients_are_refused_the_staff_scheduling_routes(
    client, clinic, db, settings, clock, sms
):
    admin = make_staff(db, settings, role="admin")
    admin_headers = staff_bearer(staff_login(client, clock, admin))
    patient_headers = patient_bearer(patient_login(client, sms, phone(5)))

    for headers, status in ((admin_headers, 403), (patient_headers, 401), ({}, 401)):
        response = client.get(
            "/staff/calendar", params={"date_from": WED.isoformat()}, headers=headers
        )
        assert response.status_code == status, response.text


# ---------------------------------------------------------------------------------------------
# STF-06: walk-in booking
# ---------------------------------------------------------------------------------------------


def walk_in(client, clinic) -> dict:
    response = client.post(
        "/staff/walk-ins",
        json={"name": "Walk In Person", "date_of_birth": "1990-01-01"},
        headers=clinic.a,
    )
    assert response.status_code == 201, response.text
    return response.json()


def book(client, clinic, person: dict, start: datetime, doctor_id=None, headers=None):
    return client.post(
        "/staff/bookings",
        json={
            "account_id": person["account_id"], "profile_id": person["profile_id"],
            "doctor_id": doctor_id or clinic.doctor_a, "service_id": clinic.service,
            "start_at": start.isoformat(),
        },
        headers=headers or clinic.a,
    )  # fmt: skip


def test_stf06_front_desk_books_a_walk_in_and_it_is_marked_portal_created(client, clinic, clock):
    person = walk_in(client, clinic)

    response = book(client, clinic, person, ist(THU, 10))

    assert response.status_code == 201, response.text
    appointment_id = response.json()["appointment_id"]
    with clinic.db.connect() as conn:
        row = conn.execute(
            text(
                "SELECT created_via, status, branch_id, account_id FROM appointments WHERE id = :i"
            ),
            {"i": appointment_id},
        ).one()
    assert (row.created_via, row.status, row.branch_id) == ("portal", "confirmed", clinic.branch_a)
    assert row.account_id == person["account_id"]
    [entry] = audit_rows(clinic.db, "booking.created_by_staff")
    assert entry.entity_id == str(appointment_id)
    calendar = client.get(
        "/staff/calendar",
        params={"date_from": THU.isoformat(), "date_to": THU.isoformat()},
        headers=clinic.a,
    ).json()
    assert [(x["appointment_id"], x["created_via"]) for x in calendar["appointments"]] == [
        (appointment_id, "portal")
    ]


def test_stf06_a_time_that_is_taken_cannot_be_double_booked(client, clinic):
    person = walk_in(client, clinic)

    response = book(client, clinic, person, ist(WED, 10))

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "slot_unavailable"
    assert count(clinic.db, "appointments") == 1


def test_stf06_a_time_outside_working_hours_is_refused(client, clinic):
    person = walk_in(client, clinic)

    assert book(client, clinic, person, ist(THU, 20)).status_code == 409


def test_stf06_a_profile_of_another_account_is_refused(client, clinic):
    person = walk_in(client, clinic)
    mixed = {"account_id": person["account_id"], "profile_id": clinic.profile}

    assert book(client, clinic, mixed, ist(THU, 10)).status_code == 404


def test_stf06_a_booking_far_ahead_gets_a_24_hour_reminder_row(client, clinic):
    person = walk_in(client, clinic)

    book(client, clinic, person, ist(THU, 10))

    with clinic.db.connect() as conn:
        types = conn.execute(
            text("SELECT type FROM notifications WHERE status = 'scheduled'")
        ).scalars().all()  # fmt: skip
    assert types == ["reminder_24h"]


# ---------------------------------------------------------------------------------------------
# STF-07: no-shows
# ---------------------------------------------------------------------------------------------


def start_earlier_today(db, appointment_id: int) -> None:
    """Move the visit to 08:00 IST today, before the clock's 09:00, so it has begun."""
    with db.begin() as conn:
        conn.execute(
            text("UPDATE appointments SET start_at = :s, end_at = :e WHERE id = :i"),
            {"s": ist(date(2026, 3, 2), 8), "e": ist(date(2026, 3, 2), 8, 30), "i": appointment_id},
        )


def test_stf07_marking_a_no_show_updates_the_status_and_counts_in_the_reports(
    client, clinic, clock, db, settings
):
    start_earlier_today(db, clinic.appointment)
    response = client.post(f"/staff/appointments/{clinic.appointment}/no-show", headers=clinic.a)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "no_show"
    assert status_of(clinic.db, clinic.appointment) == "no_show"
    assert audit_rows(clinic.db, "appointment.no_show")
    admin = make_staff(db, settings, role="admin")
    headers = staff_bearer(staff_login(client, clock, admin))
    report = client.get("/admin/reports/appointments", headers=headers).json()
    by_branch = {row["branch_id"]: row for row in report["branches"]}
    assert by_branch[clinic.branch_a]["no_show"] == 1
    assert by_branch[clinic.branch_a]["total"] == 1
    assert by_branch[clinic.branch_a]["no_show_rate"] == 1.0
    assert by_branch[clinic.branch_b]["no_show"] == 0
    assert report["overall"]["no_show"] == 1


def test_stf07_an_appointment_that_has_not_started_cannot_be_a_no_show(client, clinic):
    response = client.post(f"/staff/appointments/{clinic.appointment}/no-show", headers=clinic.a)

    assert response.status_code == 409
    assert status_of(clinic.db, clinic.appointment) == "confirmed"


def test_stf07_a_cancelled_appointment_cannot_be_a_no_show(client, clinic, clock):
    start_earlier_today(clinic.db, clinic.appointment)
    client.post(f"/staff/appointments/{clinic.appointment}/cancel", headers=clinic.a)

    response = client.post(f"/staff/appointments/{clinic.appointment}/no-show", headers=clinic.a)

    assert response.status_code == 409


# ---------------------------------------------------------------------------------------------
# Issue #223: completed visits, with the same rules as a no-show
# ---------------------------------------------------------------------------------------------


def complete(client, clinic, headers=None):
    return client.post(
        f"/staff/appointments/{clinic.appointment}/completed",
        headers=clinic.a if headers is None else headers,
    )


def test_marking_a_visit_completed_updates_the_status_and_drops_its_reminder(client, clinic):
    start_earlier_today(clinic.db, clinic.appointment)
    with clinic.db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO notifications (account_id, appointment_id, channel, type, due_at, "
                "status) VALUES (:a, :i, 'sms', 'reminder_24h', :d, 'scheduled')"
            ),
            {"a": clinic.account, "i": clinic.appointment, "d": ist(WED, 9)},
        )

    response = complete(client, clinic)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "completed"
    assert status_of(clinic.db, clinic.appointment) == "completed"
    with clinic.db.connect() as conn:
        left = conn.execute(
            text("SELECT count(*) FROM notifications WHERE status = 'scheduled'")
        ).scalar_one()
    assert left == 0


def test_a_second_press_is_refused_and_writes_nothing(client, clinic):
    start_earlier_today(clinic.db, clinic.appointment)
    assert complete(client, clinic).status_code == 200

    again = complete(client, clinic)
    no_show = client.post(f"/staff/appointments/{clinic.appointment}/no-show", headers=clinic.a)

    for response in (again, no_show):
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "not_confirmed"
    assert status_of(clinic.db, clinic.appointment) == "completed"
    assert len(audit_rows(clinic.db, "appointment.completed")) == 1
    assert audit_rows(clinic.db, "appointment.no_show") == []


def test_a_visit_that_has_not_started_cannot_be_completed(client, clinic):
    response = complete(client, clinic)

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "not_started"
    assert status_of(clinic.db, clinic.appointment) == "confirmed"
    assert audit_rows(clinic.db, "appointment.completed") == []


@pytest.mark.parametrize("status", ["cancelled", "no_show"])
def test_a_visit_that_is_not_confirmed_cannot_be_completed(client, clinic, status):
    start_earlier_today(clinic.db, clinic.appointment)
    with clinic.db.begin() as conn:
        conn.execute(text("UPDATE appointments SET status = :s"), {"s": status})

    response = complete(client, clinic)

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "not_confirmed"
    assert status_of(clinic.db, clinic.appointment) == status


# STF-05, STF-08: only the branch's own front desk completes a visit.
def test_other_roles_and_no_session_cannot_complete_a_visit(
    client, clinic, db, settings, clock, sms
):
    start_earlier_today(db, clinic.appointment)
    admin = staff_bearer(staff_login(client, clock, make_staff(db, settings, role="admin")))
    patient = patient_bearer(patient_login(client, sms, phone(223)))

    assert complete(client, clinic, admin).status_code == 403
    assert complete(client, clinic, patient).status_code == 401
    assert complete(client, clinic, {}).status_code == 401
    assert complete(client, clinic, clinic.b).status_code == 404
    assert status_of(db, clinic.appointment) == "confirmed"


def test_the_completed_audit_row_and_answer_hold_no_patient_data(client, clinic):
    start_earlier_today(clinic.db, clinic.appointment)

    response = complete(client, clinic)

    [entry] = audit_rows(clinic.db, "appointment.completed")
    assert (entry.entity, entry.entity_id) == ("appointment", str(clinic.appointment))
    assert entry.actor.startswith("user:")
    assert entry.before == {"status": "confirmed"}
    assert entry.after == {"status": "completed", "branch_id": clinic.branch_a}
    assert set(response.json()) == {
        "appointment_id", "status", "start_at", "label", "patient_notified",
    }  # fmt: skip
    for needle in (PATIENT_NAME, PATIENT_PHONE):
        assert needle not in response.text


# REP-04: the rate divides no-shows by completed plus no-shows, so it needs completed visits.
def test_rep04_completed_visits_correct_the_no_show_rate(client, clinic, db, settings, clock):
    start_earlier_today(db, clinic.appointment)
    with db.begin() as conn:
        missed = make_appointment(
            conn, account_id=clinic.account, profile_id=clinic.profile,
            start_at=ist(date(2026, 3, 2), 7), doctor_id=clinic.doctor_a,
            service_id=clinic.service, branch_id=clinic.branch_a,
        )  # fmt: skip
    admin = staff_bearer(staff_login(client, clock, make_staff(db, settings, role="admin")))

    def overall():
        response = client.get(
            "/admin/reports",
            params={"start": "2026-03-01", "end": "2026-03-08"},
            headers=admin,
        )
        assert response.status_code == 200, response.text
        return response.json()["overall"]

    client.post(f"/staff/appointments/{missed}/no-show", headers=clinic.a)
    before = overall()
    assert before["no_show_rate"] == 1.0

    assert complete(client, clinic).status_code == 200

    after = overall()
    assert after["bookings"]["completed"] == 1 and after["bookings"]["no_show"] == 1
    assert after["no_show_rate"] == 0.5
    assert after.keys() == before.keys()


def test_the_report_holds_counts_and_rates_only(client, clinic, db, settings, clock):
    admin = make_staff(db, settings, role="admin")
    headers = staff_bearer(staff_login(client, clock, admin))

    response = client.get("/admin/reports/appointments", headers=headers)

    assert response.status_code == 200
    assert PATIENT_PHONE not in response.text and PATIENT_NAME not in response.text
    assert client.get("/admin/reports/appointments", headers=clinic.a).status_code == 403


# ---------------------------------------------------------------------------------------------
# STF-21: a staff change shows in the assistant's next availability lookup
# ---------------------------------------------------------------------------------------------


def lookup(client, clinic, sms, day: date) -> list[str]:
    headers = patient_bearer(patient_login(client, sms, phone(900)))
    response = client.get(
        "/availability",
        params={
            "branch_id": clinic.branch_a, "service_id": clinic.service,
            "date_from": day.isoformat(), "date_to": day.isoformat(),
            "limit": 50,
        },
        headers=headers,
    )  # fmt: skip
    assert response.status_code == 200, response.text
    return [
        datetime.fromisoformat(s["start_at"]).astimezone(IST).strftime("%H:%M")
        for s in response.json()["slots"]
    ]


def test_stf21_time_off_and_a_booking_show_in_the_next_availability_lookup(client, clinic, sms):
    before = lookup(client, clinic, sms, THU)
    assert "10:00" in before

    assert block(client, clinic, window(THU, 9, 12)).status_code == 201
    after = lookup(client, clinic, sms, THU)

    assert "10:00" not in after and "08:30" in after and "12:00" in after


def test_stf21_a_working_hours_change_shows_in_the_next_availability_lookup(client, clinic, sms):
    thursday = [{"weekday": d, "start_time": "06:00", "end_time": "14:00"} for d in (0, 1, 2, 4)]
    assert "10:00" in lookup(client, clinic, sms, THU)

    response = client.put(
        f"/staff/doctors/{clinic.doctor_a}/working-hours",
        json={"hours": thursday},
        headers=clinic.a,
    )

    assert response.status_code == 200, response.text
    assert lookup(client, clinic, sms, THU) == []


def test_stf21_removing_time_off_brings_the_times_back(client, clinic, sms):
    created = block(client, clinic, window(THU, 9, 12)).json()
    assert "10:00" not in lookup(client, clinic, sms, THU)

    client.delete(f"/staff/doctors/{clinic.doctor_a}/time-off/{created['id']}", headers=clinic.a)

    assert "10:00" in lookup(client, clinic, sms, THU)


# ---------------------------------------------------------------------------------------------
# What staff screens may show: no chat text, no names or phones (plan sections 3, 9.7, 12)
# ---------------------------------------------------------------------------------------------


def test_staff_scheduling_responses_carry_no_chat_text_names_or_phones(client, clinic, clock):
    # A handoff thread exists for this patient; none of it may leak into the schedule screens.
    with clinic.db.begin() as conn:
        handoff = conn.execute(
            text(
                "INSERT INTO handoffs (account_id, branch_id, reason_code, priority, "
                "source_agent, summary, status, opened_at, created_at, last_patient_activity_at) "
                "VALUES (:a, :b, 'patient_request', 'normal', 'orchestrator', :s, 'open', "
                ":now, :now, :now) RETURNING id"
            ),
            {"a": clinic.account, "b": clinic.branch_a, "s": CHAT_TEXT, "now": clock.now()},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO handoff_messages (handoff_id, sender, body, created_at) "
                "VALUES (:h, 'patient', :b, :now)"
            ),
            {"h": handoff, "b": CHAT_TEXT, "now": clock.now()},
        )
    person = walk_in(client, clinic)
    hours_url = f"/staff/doctors/{clinic.doctor_a}/working-hours"
    without_wednesday = [
        {"weekday": d, "start_time": "06:00", "end_time": "14:00"} for d in range(7) if d != 2
    ]
    responses = [
        (200, client.get("/staff/doctors", headers=clinic.a)),
        (
            200,
            client.get(
                "/staff/calendar",
                params={"date_from": WED.isoformat(), "date_to": THU.isoformat()},
                headers=clinic.a,
            ),
        ),
        (200, client.get(f"/staff/appointments/{clinic.appointment}", headers=clinic.a)),
        (409, block(client, clinic, window(WED, 9, 12))),  # the conflict list
    ]
    booked = book(client, clinic, person, ist(THU, 10))
    responses += [
        (201, booked),
        (200, client.get(f"/staff/doctors/{clinic.doctor_a}/time-off", headers=clinic.a)),
        # Working-hours and shift refusals carry the conflict list too.
        (409, client.put(hours_url, json={"hours": without_wednesday}, headers=clinic.a)),
        (409, client.put(shift_url(clinic), json={"shift_id": clinic.overnight}, headers=clinic.a)),
        (200, move(client, clinic, ist(WED, 13))),
        (
            200,
            client.post(
                f"/staff/appointments/{booked.json()['appointment_id']}/cancel", headers=clinic.a
            ),
        ),
    ]
    start_earlier_today(clinic.db, clinic.appointment)
    responses += [
        (200, client.post(f"/staff/appointments/{clinic.appointment}/no-show", headers=clinic.a)),
        # Nothing confirmed is left, so the same edits now succeed.
        (200, client.put(hours_url, json={"hours": without_wednesday}, headers=clinic.a)),
        (200, client.put(shift_url(clinic), json={"shift_id": clinic.overnight}, headers=clinic.a)),
    ]

    forbidden_text = (CHAT_TEXT, PATIENT_PHONE, PATIENT_NAME, "Walk In Person", "1990-01-01")
    forbidden_keys = {"name", "phone", "email", "date_of_birth", "body", "summary"}
    for expected, response in responses:
        assert response.status_code == expected, (response.request.url, response.text)
        for needle in forbidden_text:
            assert needle not in response.text
        assert not (forbidden_keys & keys_of(response.json()))


def keys_of(value) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {k for v in value.values() for k in keys_of(v)}
    if isinstance(value, list):
        return {k for v in value for k in keys_of(v)}
    return set()


def test_staff_audit_entries_hold_no_phone_name_or_message(client, clinic):
    client.post(f"/staff/appointments/{clinic.appointment}/cancel", headers=clinic.a)
    block(client, clinic, window(THU, 9, 12))

    dump = json.dumps([tuple(map(str, row)) for row in audit_rows(clinic.db)])

    assert PATIENT_PHONE not in dump and PATIENT_NAME not in dump
