from datetime import timedelta

from sqlalchemy import text

from app.jobs.retention import run_retention
from tests.factories import first_doctor_and_service, make_account, make_appointment


def set_keep_days(db, data_class, keep_days):
    with db.begin() as conn:
        conn.execute(
            text("UPDATE retention SET keep_days = :k WHERE data_class = :c"),
            {"k": keep_days, "c": data_class},
        )


def count(db, table):
    with db.connect() as conn:
        return conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()


def add_appointments(db, clock, ages_in_days):
    """One confirmed appointment per age, each in the past, on different days (no overlaps)."""
    with db.begin() as conn:
        account_id, profile_id = make_account(conn)
        for age in ages_in_days:
            make_appointment(
                conn,
                account_id=account_id,
                profile_id=profile_id,
                start_at=clock.now() - timedelta(days=age),
            )


def test_retention_defaults_are_seeded_from_the_plan(seeded_db):
    with seeded_db.connect() as conn:
        rows = dict(conn.execute(text("SELECT data_class, keep_days FROM retention")).all())
    assert rows["chat_transcript"] == 90
    assert rows["memory_fact"] is None  # kept until the patient deletes it
    assert rows["appointment_record"] == 3 * 365
    assert rows["audit_log"] == 3 * 365
    assert rows["handoff_text"] == 90
    assert rows["handoff_metadata"] == 3 * 365
    assert rows["otp_request_log"] == 30
    assert rows["operational_record"] == 3 * 365
    assert rows["expired_pending_action"] == 1
    assert rows["expired_waitlist_entry"] == 30


def test_prv_04_the_job_follows_a_changed_retention_value(seeded_db, clock):
    """PRV-04: change a value in the retention table and the job follows the new value."""
    add_appointments(seeded_db, clock, ages_in_days=[400, 100, 20])

    # Default keep is 3 years: nothing is old enough yet.
    assert run_retention(seeded_db, clock.now())["appointment_record"] == 0
    assert count(seeded_db, "appointments") == 3

    set_keep_days(seeded_db, "appointment_record", 365)
    assert run_retention(seeded_db, clock.now())["appointment_record"] == 1  # the 400-day one
    assert count(seeded_db, "appointments") == 2

    set_keep_days(seeded_db, "appointment_record", 30)
    assert run_retention(seeded_db, clock.now())["appointment_record"] == 1  # the 100-day one
    assert count(seeded_db, "appointments") == 1  # the 20-day one stays


def test_the_job_follows_the_clock_not_real_time(seeded_db, clock):
    add_appointments(seeded_db, clock, ages_in_days=[10])
    set_keep_days(seeded_db, "appointment_record", 30)
    assert run_retention(seeded_db, clock.now())["appointment_record"] == 0
    clock.advance(days=21)  # the appointment is now 31 days old
    assert run_retention(seeded_db, clock.now())["appointment_record"] == 1


def test_audit_log_is_kept_until_its_period_ends(seeded_db, clock):
    with seeded_db.begin() as conn:
        for age in (3 * 365 + 1, 3 * 365 - 1):
            conn.execute(
                text(
                    "INSERT INTO audit_log (actor, action, entity, at) "
                    "VALUES ('system', 'x', 'y', :at)"
                ),
                {"at": clock.now() - timedelta(days=age)},
            )
    assert run_retention(seeded_db, clock.now())["audit_log"] == 1
    assert count(seeded_db, "audit_log") == 1


def test_a_null_keep_days_means_the_class_is_never_deleted_by_age(seeded_db, clock):
    add_appointments(seeded_db, clock, ages_in_days=[5000])
    set_keep_days(seeded_db, "appointment_record", None)
    result = run_retention(seeded_db, clock.now())
    assert result["appointment_record"] == 0
    assert count(seeded_db, "appointments") == 1


def test_expired_pending_actions_are_purged_a_day_after_they_expire(seeded_db, clock):
    with seeded_db.begin() as conn:
        account_id, profile_id = make_account(conn)
        doctor_id, service_id, _ = first_doctor_and_service(conn)
        conn.execute(
            text(
                "INSERT INTO pending_actions (account_id, profile_id, type, doctor_id, service_id, "
                "start_at, end_at, status, expires_at) VALUES (:a, :p, 'booking', :d, :s, "
                ":start, :end, 'expired', :exp)"
            ),
            {
                "a": account_id, "p": profile_id, "d": doctor_id, "s": service_id,
                "start": clock.now() + timedelta(days=2),
                "end": clock.now() + timedelta(days=2, minutes=30),
                "exp": clock.now() - timedelta(hours=23),
            },
        )  # fmt: skip
    assert run_retention(seeded_db, clock.now())["expired_pending_action"] == 0
    clock.advance(hours=2)
    assert run_retention(seeded_db, clock.now())["expired_pending_action"] == 1
    assert count(seeded_db, "pending_actions") == 0


def test_closed_handoffs_lose_their_text_first_and_their_metadata_later(seeded_db, clock):
    with seeded_db.begin() as conn:
        account_id, _ = make_account(conn)
        branch_id = conn.execute(text("SELECT id FROM branches LIMIT 1")).scalar_one()
        conn.execute(
            text(
                "INSERT INTO handoffs (account_id, branch_id, reason_code, priority, source_agent, "
                "summary, status, closed_at, outcome) VALUES (:a, :b, 'complaint', 'normal', "
                "'orchestrator', 'Free text a patient wrote', 'closed', :closed, 'resolved')"
            ),
            {"a": account_id, "b": branch_id, "closed": clock.now() - timedelta(days=91)},
        )
    result = run_retention(seeded_db, clock.now())
    assert result["handoff_text"] == 1
    with seeded_db.connect() as conn:
        row = conn.execute(text("SELECT summary, outcome FROM handoffs")).one()
    assert row.summary is None and row.outcome == "resolved"  # metadata remains

    clock.advance(days=3 * 365)
    assert run_retention(seeded_db, clock.now())["handoff_metadata"] == 1
    assert count(seeded_db, "handoffs") == 0


def test_116_handoff_text_counts_thread_messages_deleted_when_the_summary_is_already_null(
    seeded_db, clock
):
    with seeded_db.begin() as conn:
        account_id, _ = make_account(conn)
        branch_id = conn.execute(text("SELECT id FROM branches LIMIT 1")).scalar_one()
        handoff_id = conn.execute(
            text(
                "INSERT INTO handoffs (account_id, branch_id, reason_code, priority, source_agent, "
                "summary, status, closed_at, outcome) VALUES (:a, :b, 'complaint', 'normal', "
                "'orchestrator', NULL, 'closed', :closed, 'resolved') RETURNING id"
            ),
            {"a": account_id, "b": branch_id, "closed": clock.now() - timedelta(days=91)},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO handoff_messages (handoff_id, sender, body, created_at) "
                "VALUES (:h, 'patient', 'fake thread text', now())"
            ),
            {"h": handoff_id},
        )
    assert run_retention(seeded_db, clock.now())["handoff_text"] == 1
    assert count(seeded_db, "handoff_messages") == 0


def test_a_class_with_no_purger_is_reported_as_skipped_not_failed(seeded_db, clock, monkeypatch):
    from app.jobs import retention

    monkeypatch.delitem(retention.PURGERS, "chat_transcript")
    result = run_retention(seeded_db, clock.now())
    assert result["chat_transcript"] is None
    assert result["memory_fact"] == 0  # keep_days is NULL: kept until the patient deletes them
    assert set(retention.PURGERS) | {"chat_transcript"} >= {
        "memory_fact",
        "operational_record",
    }


def test_the_celery_task_runs_the_job_with_the_system_clock(seeded_db, settings, monkeypatch):
    from app.jobs.celery_app import retention_task

    monkeypatch.setenv("DATABASE_URL", settings.database_url)
    monkeypatch.setenv("REDIS_URL", settings.redis_url)
    monkeypatch.setenv("ENVIRONMENT", "test")
    result = retention_task.apply().get()
    assert result["appointment_record"] == 0


def test_otp_request_logs_are_purged_after_30_days(db):
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import text

    from app.jobs.retention import run_retention

    now = datetime(2026, 4, 1, tzinfo=UTC)
    with db.begin() as conn:
        for age_days in (31, 29):
            conn.execute(
                text(
                    "INSERT INTO otp_requests (phone_hash, ip_hash, nonce, code_hash, "
                    "requested_at, expires_at) VALUES ('p', 'i', 'n', 'c', :at, :at)"
                ),
                {"at": now - timedelta(days=age_days)},
            )
    results = run_retention(db, now)
    assert results["otp_request_log"] == 1
    with db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM otp_requests")).scalar_one() == 1


def add_waitlist_entry(db, window_end):
    with db.begin() as conn:
        row = conn.execute(text("SELECT id, account_id FROM patient_profiles LIMIT 1")).first()
        if row is None:
            account_id, profile_id = make_account(conn)
        else:
            profile_id, account_id = row
        _doctor_id, service_id, _branch_id = first_doctor_and_service(conn)
        conn.execute(
            text(
                "INSERT INTO waitlist (account_id, profile_id, service_id, window_start, "
                "window_end, status) VALUES (:a, :p, :s, :ws, :we, 'waiting')"
            ),
            {
                "a": account_id,
                "p": profile_id,
                "s": service_id,
                "ws": window_end - timedelta(days=3),
                "we": window_end,
            },
        )


def test_expired_waitlist_entries_are_purged_30_days_after_their_window_ends(seeded_db, clock):
    now = clock.now()
    for window_end in (
        now - timedelta(days=30, seconds=1),  # just outside the 30 days: removed
        now - timedelta(days=29, hours=23),  # just inside: kept
        now - timedelta(days=5),  # expired, inside the grace period: kept
        now + timedelta(days=2),  # still inside its window: kept
    ):
        add_waitlist_entry(seeded_db, window_end)
    with seeded_db.connect() as conn:
        appointments_before = count(seeded_db, "appointments")
        accounts_before = count(seeded_db, "patient_accounts")

    assert run_retention(seeded_db, now)["expired_waitlist_entry"] == 1

    with seeded_db.connect() as conn:
        left = (
            conn.execute(text("SELECT window_end FROM waitlist ORDER BY window_end"))
            .scalars()
            .all()
        )
    assert left == sorted(
        [
            now - timedelta(days=29, hours=23),
            now - timedelta(days=5),
            now + timedelta(days=2),
        ]
    )
    # Other tables are not touched.
    assert count(seeded_db, "appointments") == appointments_before
    assert count(seeded_db, "patient_accounts") == accounts_before


def test_the_waitlist_grace_period_follows_the_retention_row(seeded_db, clock):
    add_waitlist_entry(seeded_db, clock.now() - timedelta(days=10))
    assert run_retention(seeded_db, clock.now())["expired_waitlist_entry"] == 0
    set_keep_days(seeded_db, "expired_waitlist_entry", 7)
    assert run_retention(seeded_db, clock.now())["expired_waitlist_entry"] == 1
    assert count(seeded_db, "waitlist") == 0
