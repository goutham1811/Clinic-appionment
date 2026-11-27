from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.timeutil import to_branch_time
from tests.factories import first_doctor_and_service, make_account, make_appointment

IST = ZoneInfo("Asia/Kolkata")


def test_avl_14_there_is_no_pre_generated_slots_table(db):
    """AVL-14: availability is computed on demand, so no table holds slots."""
    with db.connect() as conn:
        tables = (
            conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
                )
            )
            .scalars()
            .all()
        )
    assert tables, "the migration created no tables"
    assert [t for t in tables if "slot" in t] == []
    assert {"appointments", "pending_actions", "working_hours", "time_off", "retention"} <= set(
        tables
    )


def test_avl_15_every_timestamp_column_is_timestamptz(db):
    """AVL-15 (storage): no column stores a timestamp without a time zone."""
    with db.connect() as conn:
        naive = (
            conn.execute(
                text(
                    "SELECT table_name || '.' || column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND data_type = 'timestamp without time zone'"
                )
            )
            .scalars()
            .all()
        )
        aware = conn.execute(
            text(
                "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' "
                "AND data_type = 'timestamp with time zone'"
            )
        ).scalar_one()
    assert naive == []
    assert aware > 10


def test_avl_15_values_are_stored_in_utc_and_shown_in_the_branch_timezone(seeded_db):
    """AVL-15 (display): a slot after midnight keeps its real date in the branch timezone."""
    local = datetime(2026, 3, 3, 0, 30, tzinfo=IST)  # 00:30 IST on 3 March
    with seeded_db.begin() as conn:
        doctor_id = first_doctor_and_service(conn)[0]
        conn.execute(
            text(
                "INSERT INTO time_off (doctor_id, start_at, end_at, reason) "
                "VALUES (:d, :s, :e, 'test')"
            ),
            {"d": doctor_id, "s": local, "e": local + timedelta(hours=1)},
        )
    with seeded_db.connect() as conn:
        assert conn.execute(text("SHOW timezone")).scalar_one() == "UTC"
        stored = conn.execute(text("SELECT start_at FROM time_off")).scalar_one()
        tz_name = conn.execute(
            text("SELECT b.timezone FROM branches b JOIN doctors d ON d.branch_id = b.id LIMIT 1")
        ).scalar_one()
    assert stored.utcoffset() == timedelta(0)
    assert stored == datetime(2026, 3, 2, 19, 0, tzinfo=UTC)  # 19:00 UTC on 2 March
    shown = to_branch_time(stored, tz_name)
    assert (shown.year, shown.month, shown.day, shown.hour, shown.minute) == (2026, 3, 3, 0, 30)
    assert shown.tzinfo == IST


def test_to_branch_time_refuses_naive_datetimes():
    with pytest.raises(ValueError):
        to_branch_time(datetime(2026, 3, 2, 9, 0), "Asia/Kolkata")


def test_overlapping_appointments_for_one_doctor_are_refused_by_the_database(seeded_db):
    start = datetime(2026, 3, 5, 4, 0, tzinfo=UTC)
    with seeded_db.begin() as conn:
        account_id, profile_id = make_account(conn)
        make_appointment(conn, account_id=account_id, profile_id=profile_id, start_at=start)
    with pytest.raises(IntegrityError), seeded_db.begin() as conn:
        make_appointment(
            conn,
            account_id=account_id,
            profile_id=profile_id,
            start_at=start + timedelta(minutes=15),
        )


def test_back_to_back_and_cancelled_appointments_do_not_conflict(seeded_db):
    start = datetime(2026, 3, 5, 4, 0, tzinfo=UTC)
    with seeded_db.begin() as conn:
        account_id, profile_id = make_account(conn)
        kw = {"account_id": account_id, "profile_id": profile_id}
        make_appointment(conn, start_at=start, **kw)
        make_appointment(conn, start_at=start + timedelta(minutes=30), **kw)
        make_appointment(conn, start_at=start, status="cancelled", **kw)


def test_one_pending_action_per_account_and_no_overlapping_reservations(seeded_db):
    start = datetime(2026, 3, 5, 4, 0, tzinfo=UTC)
    insert = text(
        "INSERT INTO pending_actions (account_id, profile_id, type, doctor_id, service_id, "
        "start_at, end_at, status, expires_at) "
        "VALUES (:a, :p, 'booking', :d, :s, :start, :end, 'pending', :exp)"
    )
    with seeded_db.begin() as conn:
        a1, p1 = make_account(conn, "+910000000001")
        a2, p2 = make_account(conn, "+910000000002")
        doctor_id, service_id, _ = first_doctor_and_service(conn)

    def params(account, profile, at):
        return {
            "a": account, "p": profile, "d": doctor_id, "s": service_id,
            "start": at, "end": at + timedelta(minutes=30), "exp": at,
        }  # fmt: skip

    with seeded_db.begin() as conn:
        conn.execute(insert, params(a1, p1, start))
    with pytest.raises(IntegrityError), seeded_db.begin() as conn:  # second pending, same account
        conn.execute(insert, params(a1, p1, start + timedelta(hours=2)))
    with pytest.raises(IntegrityError), seeded_db.begin() as conn:  # same doctor, overlapping time
        conn.execute(insert, params(a2, p2, start + timedelta(minutes=15)))
    with seeded_db.begin() as conn:  # a non-overlapping time is fine
        conn.execute(insert, params(a2, p2, start + timedelta(hours=1)))


def test_no_doctor_role_exists(db):
    """AUTH-18: doctors have no credentials in v1."""
    with pytest.raises(IntegrityError), db.begin() as conn:
        conn.execute(
            text("INSERT INTO users (role, email) VALUES ('doctor', 'doctor@example.invalid')")
        )


def test_a_minor_needs_a_guardian_consent_timestamp(db):
    with db.begin() as conn:
        account_id, _ = make_account(conn)
    insert = text(
        "INSERT INTO patient_profiles "
        "(account_id, name, relationship, is_minor, guardian_consent_at) "
        "VALUES (:a, 'Test Child', 'child', true, :consent)"
    )
    with pytest.raises(IntegrityError), db.begin() as conn:
        conn.execute(insert, {"a": account_id, "consent": None})
    with db.begin() as conn:
        conn.execute(insert, {"a": account_id, "consent": datetime(2026, 3, 2, tzinfo=UTC)})
