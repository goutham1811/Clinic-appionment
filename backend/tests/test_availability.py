"""Availability (plan section 6, 7; Appendix A.3.3: AVL-01 to AVL-09, AVL-11).

The clock starts at Monday 2026-03-02 09:00 IST. Each test builds the small clinic it needs.
"""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from tests.auth_helpers import bearer, login, phone
from tests.factories import (
    make_account,
    make_appointment,
    make_branch,
    make_doctor,
    make_pending_booking,
    make_service,
    make_shift,
    make_specialty,
    make_time_off,
)

IST = ZoneInfo("Asia/Kolkata")
TODAY = date(2026, 3, 2)  # a Monday, in the branch timezone
TOMORROW = TODAY + timedelta(days=1)


def ist(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)


def start_times(body: dict, doctor_id: int | None = None) -> list[datetime]:
    return [
        datetime.fromisoformat(slot["start_at"]).astimezone(IST)
        for slot in body["slots"]
        if doctor_id is None or slot["doctor_id"] == doctor_id
    ]


def local_hhmm(values: list[datetime]) -> list[str]:
    return [value.strftime("%H:%M") for value in values]


@pytest.fixture
def clinic(db):
    """One branch, one 30-minute service, one doctor on the 06:00 to 14:00 shift, every day."""
    from datetime import time

    with db.begin() as conn:
        branch = make_branch(conn)
        specialty = make_specialty(conn)
        service = make_service(conn, specialty, duration_min=30)
        morning = make_shift(conn, "Morning", time(6, 0), time(14, 0))
        overnight = make_shift(conn, "Overnight", time(22, 0), time(6, 0))
        doctor = make_doctor(
            conn,
            branch_id=branch,
            specialty_id=specialty,
            shift_id=morning,
            service_ids=[service],
        )
    return SimpleNamespace(
        db=db,
        branch=branch,
        specialty=specialty,
        service=service,
        morning=morning,
        overnight=overnight,
        doctor=doctor,
    )


@pytest.fixture(autouse=True)
def patient(client, sms):
    """Availability is a scheduling route: every request here comes from a logged-in patient."""
    client.headers.update(bearer(login(client, sms, phone(900))))


def availability(client, clinic, day_from: date, day_to: date | None = None, **params):
    query = {
        "branch_id": clinic.branch,
        "service_id": clinic.service,
        "date_from": day_from.isoformat(),
        "date_to": (day_to or day_from).isoformat(),
        **params,
    }
    return client.get("/availability", params=query)


def day(client, clinic, the_day: date, **params) -> dict:
    response = availability(client, clinic, the_day, **params)
    assert response.status_code == 200, response.text
    return response.json()


def test_a_working_day_offers_times_inside_the_shift(client, clinic):
    body = day(client, clinic, TOMORROW)
    times = local_hhmm(start_times(body))
    assert times[0] == "06:00"
    assert times[-1] == "13:30"
    assert body["coverage"]["has_cover"] is True
    assert body["timezone"] == "Asia/Kolkata"


def test_avl_01_open_times_exclude_appointments_pending_reservations_and_time_off(client, clinic):
    with clinic.db.begin() as conn:
        account_id, profile_id = make_account(conn)
        other_account, other_profile = make_account(conn, "+910000000002")
        make_appointment(
            conn,
            account_id=account_id,
            profile_id=profile_id,
            start_at=ist(TOMORROW, 8, 0),
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )
        make_pending_booking(
            conn,
            account_id=other_account,
            profile_id=other_profile,
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            start_at=ist(TOMORROW, 9, 0),
            end_at=ist(TOMORROW, 9, 30),
            expires_at=ist(TODAY, 9, 5),
        )
        make_time_off(conn, clinic.doctor, ist(TOMORROW, 10, 0), ist(TOMORROW, 11, 0))
    times = local_hhmm(start_times(day(client, clinic, TOMORROW)))
    # Appointment 08:00 to 08:30: 07:45 (ends 08:15) and 08:15 collide, 07:30 and 08:30 do not.
    for blocked in ("07:45", "08:00", "08:15"):
        assert blocked not in times
    for open_time in ("07:30", "08:30"):
        assert open_time in times
    # Pending reservation 09:00 to 09:30.
    for blocked in ("08:45", "09:00", "09:15"):
        assert blocked not in times
    assert "09:30" in times
    # Time off 10:00 to 11:00.
    for blocked in ("09:45", "10:00", "10:15", "10:30", "10:45"):
        assert blocked not in times
    assert "11:00" in times


def test_an_expired_pending_reservation_no_longer_blocks_a_time(client, clinic):
    with clinic.db.begin() as conn:
        account_id, profile_id = make_account(conn)
        make_pending_booking(
            conn,
            account_id=account_id,
            profile_id=profile_id,
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            start_at=ist(TOMORROW, 9, 0),
            end_at=ist(TOMORROW, 9, 30),
            expires_at=ist(TODAY, 9, 5),
        )
    assert "09:00" not in local_hhmm(start_times(day(client, clinic, TOMORROW)))  # clock: 09:00
    client.app.state.clock.advance(minutes=6)  # expires_at is checked on every read
    assert "09:00" in local_hhmm(start_times(day(client, clinic, TOMORROW)))


def test_cancelled_appointments_do_not_block_times(client, clinic):
    with clinic.db.begin() as conn:
        account_id, profile_id = make_account(conn)
        make_appointment(
            conn,
            account_id=account_id,
            profile_id=profile_id,
            start_at=ist(TOMORROW, 8, 0),
            status="cancelled",
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )
    assert "08:00" in local_hhmm(start_times(day(client, clinic, TOMORROW)))


def test_avl_02_start_times_fall_on_a_15_minute_grid(client, clinic):
    with clinic.db.begin() as conn:
        odd = make_service(conn, clinic.specialty, name="Odd length", duration_min=25)
        conn.execute(
            text("INSERT INTO doctor_services (doctor_id, service_id) VALUES (:d, :s)"),
            {"d": clinic.doctor, "s": odd},
        )
    clinic.service = odd
    times = start_times(day(client, clinic, TOMORROW))
    assert times
    assert all(t.minute % 15 == 0 and t.second == 0 for t in times)
    assert local_hhmm(times)[-1] == "13:30"  # 13:30 + 25 minutes fits; 13:45 + 25 does not


def test_avl_03_a_service_buffer_follows_each_appointment(client, clinic):
    with clinic.db.begin() as conn:
        buffered = make_service(
            conn, clinic.specialty, name="Buffered", duration_min=30, buffer_min=10
        )
        conn.execute(
            text("INSERT INTO doctor_services (doctor_id, service_id) VALUES (:d, :s)"),
            {"d": clinic.doctor, "s": buffered},
        )
        account_id, profile_id = make_account(conn)
        make_appointment(
            conn,
            account_id=account_id,
            profile_id=profile_id,
            start_at=ist(TOMORROW, 9, 0),
            doctor_id=clinic.doctor,
            service_id=buffered,
            branch_id=clinic.branch,
        )
    clinic.service = buffered
    times = local_hhmm(start_times(day(client, clinic, TOMORROW)))
    after_nine = [t for t in times if t > "09:00"]
    assert after_nine[0] == "09:45"  # 09:30 end plus 10 minutes, rounded up to the grid
    assert "09:30" not in times


def test_avl_04_the_appointment_must_finish_inside_the_shift(client, clinic):
    times = local_hhmm(start_times(day(client, clinic, TOMORROW)))
    assert times[-1] == "13:30"
    assert "13:45" not in times


def test_avl_05_overnight_slots_keep_their_real_date(client, clinic):
    with clinic.db.begin() as conn:
        night_doctor = make_doctor(
            conn,
            branch_id=clinic.branch,
            specialty_id=clinic.specialty,
            shift_id=clinic.overnight,
            service_ids=[clinic.service],
            name="Dr. Night",
        )
    body = day(client, clinic, TOMORROW, doctor_id=night_doctor)
    first = body["slots"][0]
    # The shift that began at 22:00 today is still running at 00:30, which is tomorrow.
    assert first["start_local"].startswith("2026-03-03T00:00")
    half_past_midnight = [
        s for s in body["slots"] if s["start_local"].startswith("2026-03-03T00:30")
    ]
    assert len(half_past_midnight) == 1
    assert half_past_midnight[0]["start_at"].startswith("2026-03-02T19:00")  # stored in UTC
    assert "3 March 2026" in half_past_midnight[0]["label"]  # the full date is always stated
    # The same shift's evening part belongs to its own date and is not mixed in.
    by_date = {t.date() for t in start_times(body)}
    assert by_date == {TOMORROW}
    # 23:45 to 00:15 runs across midnight inside one shift and keeps its start date.
    assert max(local_hhmm(start_times(body))) == "23:45"


def test_avl_05_overnight_slots_end_on_the_next_morning(client, clinic):
    with clinic.db.begin() as conn:
        night_doctor = make_doctor(
            conn,
            branch_id=clinic.branch,
            specialty_id=clinic.specialty,
            shift_id=clinic.overnight,
            service_ids=[clinic.service],
            name="Dr. Night",
        )
    times = start_times(day(client, clinic, TOMORROW, doctor_id=night_doctor))
    spill = sorted(t for t in times if t.hour < 6)
    assert spill[0] == ist(TOMORROW, 0, 0)
    assert spill[-1] == ist(TOMORROW, 5, 30)  # 05:30 + 30 minutes ends exactly at 06:00


def test_avl_06_a_weekly_day_off_offers_nothing(client, db):
    from datetime import time

    with db.begin() as conn:
        branch = make_branch(conn)
        specialty = make_specialty(conn)
        service = make_service(conn, specialty)
        shift = make_shift(conn, "Morning", time(6, 0), time(14, 0))
        doctor = make_doctor(
            conn,
            branch_id=branch,
            specialty_id=specialty,
            shift_id=shift,
            service_ids=[service],
            weekdays=[0, 1, 2, 4, 5, 6],  # Thursday (3) is the day off
        )
    clinic = SimpleNamespace(branch=branch, service=service)
    thursday = date(2026, 3, 5)
    assert thursday.weekday() == 3
    body = day(client, clinic, thursday)
    assert body["slots"] == []
    assert body["coverage"]["has_cover"] is True  # the clinic covers these hours on other days
    assert start_times(day(client, clinic, thursday - timedelta(days=1)), doctor)


def test_116_doctors_with_no_working_hours_give_no_cover(client, clinic):
    with clinic.db.begin() as conn:
        conn.execute(text("DELETE FROM working_hours"))
    body = day(client, clinic, TOMORROW)
    assert body["slots"] == []
    assert body["coverage"]["has_cover"] is False
    assert body["coverage"]["reason"] == "no_doctors"


def test_avl_07_no_cover_at_the_requested_hour_is_stated(client, clinic):
    body = day(client, clinic, TOMORROW, from_time="03:00", to_time="04:00")
    assert body["slots"] == []
    coverage = body["coverage"]
    assert coverage["has_cover"] is False
    assert coverage["reason"] == "no_cover_at_requested_time"
    assert coverage["requested"] == {"from_time": "03:00", "to_time": "04:00"}
    assert coverage["cover_hours"] == [{"from_time": "06:00", "to_time": "14:00"}]
    assert "03:00" in coverage["message"]
    assert "06:00" in coverage["message"]


def test_a_named_time_of_day_filters_slots_and_checks_cover(client, clinic):
    morning = day(client, clinic, TOMORROW, time_of_day="morning")
    assert morning["slots"]
    assert all(6 <= t.hour < 12 for t in start_times(morning))
    night = day(client, clinic, TOMORROW, time_of_day="night")
    assert night["slots"] == []
    assert night["coverage"]["has_cover"] is False


def test_overnight_cover_is_recognised_for_a_night_request(client, clinic):
    with clinic.db.begin() as conn:
        make_doctor(
            conn,
            branch_id=clinic.branch,
            specialty_id=clinic.specialty,
            shift_id=clinic.overnight,
            service_ids=[clinic.service],
            name="Dr. Night",
        )
    body = day(client, clinic, TOMORROW, from_time="03:00", to_time="04:00")
    assert body["coverage"]["has_cover"] is True
    assert {t.hour for t in start_times(body)} == {3}


def test_avl_08_the_booking_window_is_60_days(client, clinic):
    last_day = TODAY + timedelta(days=60)
    assert start_times(day(client, clinic, last_day))
    beyond = day(client, clinic, last_day + timedelta(days=1))
    assert beyond["slots"] == []


def test_avl_08_the_window_follows_the_policy_value(client, clinic):
    with clinic.db.begin() as conn:
        conn.execute(text("UPDATE policies SET value = '90' WHERE key = 'booking_window_days'"))
    assert start_times(day(client, clinic, TODAY + timedelta(days=90)))
    assert day(client, clinic, TODAY + timedelta(days=91))["slots"] == []


def test_avl_09_at_least_two_hours_notice_for_same_day_times(client, clinic):
    times = local_hhmm(start_times(day(client, clinic, TODAY)))
    assert "10:30" not in times
    assert "10:45" not in times
    assert "11:00" in times
    assert times[0] == "11:00"


def test_avl_11_only_the_requested_branchs_doctors_appear(client, clinic):
    with clinic.db.begin() as conn:
        other_branch = make_branch(conn, "Other Branch")
        other_doctor = make_doctor(
            conn,
            branch_id=other_branch,
            specialty_id=clinic.specialty,
            shift_id=clinic.morning,
            service_ids=[clinic.service],
            name="Dr. Elsewhere",
        )
    here = day(client, clinic, TOMORROW)
    assert {s["doctor_id"] for s in here["slots"]} == {clinic.doctor}
    there = SimpleNamespace(branch=other_branch, service=clinic.service)
    elsewhere = day(client, there, TOMORROW)
    assert {s["doctor_id"] for s in elsewhere["slots"]} == {other_doctor}


def test_a_doctor_filter_narrows_the_result_and_must_belong_to_the_branch(client, clinic):
    with clinic.db.begin() as conn:
        second = make_doctor(
            conn,
            branch_id=clinic.branch,
            specialty_id=clinic.specialty,
            shift_id=clinic.morning,
            service_ids=[clinic.service],
            name="Dr. Second",
        )
        other_branch = make_branch(conn, "Other Branch")
        stranger = make_doctor(
            conn,
            branch_id=other_branch,
            specialty_id=clinic.specialty,
            shift_id=clinic.morning,
            service_ids=[clinic.service],
            name="Dr. Stranger",
        )
    assert {s["doctor_id"] for s in day(client, clinic, TOMORROW)["slots"]} == {
        clinic.doctor,
        second,
    }
    only = day(client, clinic, TOMORROW, doctor_id=second)
    assert {s["doctor_id"] for s in only["slots"]} == {second}
    assert availability(client, clinic, TOMORROW, doctor_id=stranger).status_code == 404


def test_only_doctors_who_offer_the_service_are_considered(client, clinic):
    with clinic.db.begin() as conn:
        other_service = make_service(conn, clinic.specialty, name="Something else")
        make_doctor(
            conn,
            branch_id=clinic.branch,
            specialty_id=clinic.specialty,
            shift_id=clinic.morning,
            service_ids=[other_service],
            name="Dr. Other Service",
        )
    assert {s["doctor_id"] for s in day(client, clinic, TOMORROW)["slots"]} == {clinic.doctor}


def test_inactive_doctors_are_not_offered(client, clinic):
    with clinic.db.begin() as conn:
        conn.execute(text("UPDATE doctors SET active = false WHERE id = :d"), {"d": clinic.doctor})
    body = day(client, clinic, TOMORROW)
    assert body["slots"] == []
    assert body["coverage"]["reason"] == "no_doctors"


def test_unknown_branch_or_service_is_not_found(client, clinic):
    bad_branch = SimpleNamespace(branch=999999, service=clinic.service)
    assert availability(client, bad_branch, TOMORROW).status_code == 404
    bad_service = SimpleNamespace(branch=clinic.branch, service=999999)
    assert availability(client, bad_service, TOMORROW).status_code == 404


def test_a_date_range_spans_several_days_and_is_capped(client, clinic):
    response = availability(client, clinic, TOMORROW, TOMORROW + timedelta(days=2))
    body = response.json()
    assert {t.date() for t in start_times(body)} == {TOMORROW + timedelta(days=n) for n in range(3)}
    too_long = availability(client, clinic, TOMORROW, TOMORROW + timedelta(days=60))
    assert too_long.status_code == 422
    backwards = availability(client, clinic, TOMORROW, TODAY)
    assert backwards.status_code == 422


def test_the_number_of_slots_returned_is_clamped(client, clinic):
    body = day(client, clinic, TOMORROW, limit=5)
    assert len(body["slots"]) == 5
    assert body["truncated"] is True
    assert day(client, clinic, TOMORROW)["truncated"] is False


def test_an_anonymous_visitor_cannot_ask_for_availability(client, clinic):
    client.headers.pop("Authorization")
    response = availability(client, clinic, TOMORROW)
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "unauthenticated"


def test_stored_times_are_utc_and_the_response_is_shown_in_branch_time(client, clinic):
    slot = day(client, clinic, TOMORROW)["slots"][0]
    assert slot["start_at"].endswith("Z") or slot["start_at"].endswith("+00:00")
    assert datetime.fromisoformat(slot["start_at"]).utcoffset() == timedelta(0)
    assert slot["start_local"].endswith("+05:30")
    assert datetime.fromisoformat(slot["start_local"]) == datetime.fromisoformat(slot["start_at"])
    assert datetime.fromisoformat(slot["start_at"]).astimezone(UTC).hour == 0  # 06:00 IST
