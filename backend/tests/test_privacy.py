"""Privacy, retention and deletion: PRV-01 to 03, 05 to 08 and 12 to 16 (plan 8.7, 12; D35, D54).

PRV-04 lives in test_retention.py. Phones and text here are obvious fakes.
"""

from datetime import timedelta

import pytest
from sqlalchemy import text

from app.handoffs import close_silent_handoffs
from app.jobs.retention import run_retention
from tests.auth_helpers import PHONE_A, PHONE_B, bearer, login
from tests.factories import (
    first_doctor_and_service,
    make_account,
    make_appointment,
    make_pending_booking,
    make_profile,
)
from tests.staff_helpers import audit_rows

DAY = timedelta(days=1)


def scalar(db, sql, **params):
    with db.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


def set_keep_days(db, data_class, keep_days):
    with db.begin() as conn:
        conn.execute(
            text("UPDATE retention SET keep_days = :k WHERE data_class = :c"),
            {"k": keep_days, "c": data_class},
        )


def add_chat(conn, account_id, created_at, body="fake chat text"):
    conn.execute(
        text(
            "INSERT INTO chat_messages (account_id, role, body, created_at) "
            "VALUES (:a, 'patient', :b, :t)"
        ),
        {"a": account_id, "b": body, "t": created_at},
    )


def add_fact(conn, account_id, created_at, key="language", value="Hindi"):
    return conn.execute(
        text(
            "INSERT INTO memory_facts (account_id, key, value, created_at) "
            "VALUES (:a, :k, :v, :t) RETURNING id"
        ),
        {"a": account_id, "k": key, "v": value, "t": created_at},
    ).scalar_one()


def add_handoff(conn, account_id, branch_id, *, closed_at=None, summary="fake summary"):
    handoff_id = conn.execute(
        text(
            "INSERT INTO handoffs (account_id, branch_id, reason_code, source_agent, summary, "
            "status, opened_at, closed_at, outcome) "
            "VALUES (:a, :b, 'patient_asked', 'orchestrator', :s, :st, :o, :c, :out) RETURNING id"
        ),
        {
            "a": account_id,
            "b": branch_id,
            "s": summary,
            "st": "closed" if closed_at else "open",
            "o": (closed_at or timestamp_now(conn)) - DAY,
            "c": closed_at,
            "out": "resolved" if closed_at else None,
        },
    ).scalar_one()
    conn.execute(
        text(
            "INSERT INTO handoff_messages (handoff_id, sender, body, created_at) "
            "VALUES (:h, 'patient', 'fake thread text', now())"
        ),
        {"h": handoff_id},
    )
    return handoff_id


def timestamp_now(conn):
    return conn.execute(text("SELECT now()")).scalar_one()


def test_prv_01_chat_older_than_90_days_is_deleted(seeded_db, clock):
    with seeded_db.begin() as conn:
        account_id, _ = make_account(conn)
        add_chat(conn, account_id, clock.now() - 91 * DAY)
        add_chat(conn, account_id, clock.now() - 89 * DAY)

    assert run_retention(seeded_db, clock.now())["chat_transcript"] == 1
    assert scalar(seeded_db, "SELECT count(*) FROM chat_messages") == 1


def test_prv_02_memory_facts_outlive_the_chat_retention(seeded_db, clock):
    with seeded_db.begin() as conn:
        account_id, _ = make_account(conn)
        add_fact(conn, account_id, clock.now() - 400 * DAY)

    clock.advance(days=400)
    run_retention(seeded_db, clock.now())
    assert scalar(seeded_db, "SELECT count(*) FROM memory_facts") == 1


def test_prv_03_appointments_and_audit_go_after_three_years_not_earlier(seeded_db, clock):
    three_years = 3 * 365
    with seeded_db.begin() as conn:
        account_id, profile_id = make_account(conn)
        make_appointment(
            conn,
            account_id=account_id,
            profile_id=profile_id,
            start_at=clock.now() - (three_years - 2) * DAY,
        )
        for age in (three_years + 1, three_years - 1):
            conn.execute(
                text(
                    "INSERT INTO audit_log (actor, action, entity, at) VALUES ('t', 'x', 'y', :a)"
                ),
                {"a": clock.now() - age * DAY},
            )

    results = run_retention(seeded_db, clock.now())
    assert results["audit_log"] == 1
    assert results["appointment_record"] == 0
    assert scalar(seeded_db, "SELECT count(*) FROM appointments") == 1

    clock.advance(days=3)
    assert run_retention(seeded_db, clock.now())["appointment_record"] == 1
    assert scalar(seeded_db, "SELECT count(*) FROM appointments") == 0


def _patient_with_everything(db, clock):
    """An account with a child profile, chat, memory, tickets, a pending hold and an appointment."""
    with db.begin() as conn:
        account_id, self_profile = make_account(conn, PHONE_B)
        child = make_profile(
            conn, account_id, name="Fake Child", minor=True, consent_at=clock.now() - DAY
        )
        spare = make_profile(conn, account_id, name="Fake Spouse", relationship="spouse")
        doctor_id, service_id, branch_id = first_doctor_and_service(conn)
        appointment_id = make_appointment(
            conn,
            account_id=account_id,
            profile_id=child,
            start_at=clock.now() + 10 * DAY,
        )
        make_pending_booking(
            conn,
            account_id=account_id,
            profile_id=self_profile,
            doctor_id=doctor_id,
            service_id=service_id,
            start_at=clock.now() + 11 * DAY,
            end_at=clock.now() + 11 * DAY + timedelta(minutes=30),
            expires_at=clock.now() + timedelta(minutes=5),
        )
        add_chat(conn, account_id, clock.now() - DAY)
        add_fact(conn, account_id, clock.now() - DAY)
        add_handoff(conn, account_id, branch_id, closed_at=clock.now() - 5 * DAY)
        add_handoff(conn, account_id, branch_id)
    return account_id, self_profile, child, spare, appointment_id


def _request_deletion(client, sms):
    session = login(client, sms, PHONE_B)
    return client.post("/account/deletion-request", headers=bearer(session))


@pytest.mark.usefixtures("seeded_db")
def test_prv_05_deletion_request_removes_chats_memory_and_dependent_details(client, sms, db, clock):
    account_id, _self, child, spare, _appt = _patient_with_everything(db, clock)

    assert _request_deletion(client, sms).status_code == 200

    assert scalar(db, "SELECT count(*) FROM chat_messages") == 0
    assert scalar(db, "SELECT count(*) FROM memory_facts") == 0
    assert scalar(db, "SELECT count(*) FROM pending_actions") == 0
    # The spouse profile has no appointment, so it goes; the child's is kept but stripped.
    assert scalar(db, "SELECT count(*) FROM patient_profiles WHERE id = :i", i=spare) == 0
    kept = scalar(
        db,
        "SELECT count(*) FROM patient_profiles WHERE id = :i "
        "AND date_of_birth IS NULL AND name NOT LIKE '%Child%'",
        i=child,
    )
    assert kept == 1


@pytest.mark.usefixtures("seeded_db")
def test_prv_06_name_and_phone_become_a_token_and_minimal_rows_remain(client, sms, db, clock):
    account_id, _self, _child, _spare, appointment_id = _patient_with_everything(db, clock)

    _request_deletion(client, sms)

    with db.connect() as conn:
        account = conn.execute(
            text("SELECT phone, deleted_at, user_id FROM patient_accounts WHERE id = :a"),
            {"a": account_id},
        ).one()
        user = conn.execute(
            text("SELECT name, phone, email FROM users WHERE id = :u"), {"u": account.user_id}
        ).one()
        names = conn.execute(text("SELECT name FROM patient_profiles")).scalars().all()
    assert PHONE_B not in account.phone
    assert account.deleted_at is not None
    assert (user.name, user.phone, user.email) == (None, None, None)
    assert not any("Fake" in n or "Test" in n for n in names)
    assert scalar(db, "SELECT count(*) FROM appointments WHERE id = :i", i=appointment_id) == 1
    # Signed out at once, and the number no longer finds the account.
    assert (
        scalar(db, "SELECT count(*) FROM patient_sessions WHERE account_id = :a", a=account_id) == 0
    )
    audit = scalar(db, "SELECT count(*) FROM audit_log WHERE action = 'account.deletion_requested'")
    assert audit == 1
    dump = scalar(
        db,
        "SELECT string_agg(coalesce(before::text, '') || coalesce(after::text, ''), '') "
        "FROM audit_log WHERE action = 'account.deletion_requested'",
    )
    assert PHONE_B not in (dump or "")


@pytest.mark.usefixtures("seeded_db")
def test_a_scheduled_reminder_for_a_kept_future_appointment_is_cancelled_on_deletion(
    client, sms, db, clock
):
    account_id, _self, _child, _spare, appointment_id = _patient_with_everything(db, clock)
    with db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO notifications (account_id, type, channel, status, appointment_id, "
                "due_at) VALUES (:a, 'reminder_24h', 'sms', 'scheduled', :ap, :due)"
            ),
            {"a": account_id, "ap": appointment_id, "due": clock.now() + DAY},
        )

    _request_deletion(client, sms)

    assert scalar(db, "SELECT count(*) FROM appointments WHERE id = :i", i=appointment_id) == 1
    status = scalar(
        db, "SELECT status FROM notifications WHERE appointment_id = :i", i=appointment_id
    )
    assert status == "cancelled"


@pytest.mark.usefixtures("seeded_db")
def test_prv_07_minimal_rows_go_when_their_retention_ends(client, sms, db, clock):
    account_id, _self, child, _spare, appointment_id = _patient_with_everything(db, clock)
    _request_deletion(client, sms)
    with db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO notifications (account_id, type, status, sent_at) "
                "VALUES (:a, 'handoff', 'sent', :t)"
            ),
            {"a": account_id, "t": clock.now()},
        )

    clock.advance(days=10 + 3 * 365 + 1)
    close_silent_handoffs(db, clock.now())  # the scheduled job closes the finished placeholder
    run_retention(db, clock.now())
    # The placeholder is ticket metadata too: it keeps the shell until its own 3 years end.
    assert scalar(db, "SELECT count(*) FROM patient_accounts") == 1
    clock.advance(days=3 * 365 + 1)
    run_retention(db, clock.now())

    assert scalar(db, "SELECT count(*) FROM notifications") == 0
    assert scalar(db, "SELECT count(*) FROM appointments") == 0
    assert scalar(db, "SELECT count(*) FROM patient_profiles") == 0
    assert scalar(db, "SELECT count(*) FROM patient_accounts") == 0
    assert scalar(db, "SELECT count(*) FROM users") == 0


def test_prv_08_patient_views_and_deletes_memory_facts(client, sms, db, clock):
    with db.begin() as conn:
        account_id, _ = make_account(conn, PHONE_A)
        other_account, _ = make_account(conn, PHONE_B)
        mine = add_fact(conn, account_id, clock.now(), "language", "Hindi")
        add_fact(conn, account_id, clock.now(), "branch", "North")
        theirs = add_fact(conn, other_account, clock.now(), "language", "Tamil")
    headers = bearer(login(client, sms, PHONE_A))

    shown = client.get("/account/memory", headers=headers).json()["facts"]
    assert sorted(f["key"] for f in shown) == ["branch", "language"]

    assert client.delete(f"/account/memory/{mine}", headers=headers).status_code == 200
    assert client.delete(f"/account/memory/{theirs}", headers=headers).status_code == 404
    assert scalar(db, "SELECT count(*) FROM memory_facts WHERE id = :i", i=theirs) == 1

    assert client.delete("/account/memory", headers=headers).status_code == 200
    assert client.get("/account/memory", headers=headers).json()["facts"] == []
    assert client.get("/account/memory").status_code == 401


def test_prv_12_closed_ticket_text_goes_after_90_days_metadata_stays(seeded_db, clock):
    with seeded_db.begin() as conn:
        account_id, _ = make_account(conn)
        _d, _s, branch_id = first_doctor_and_service(conn)
        add_handoff(conn, account_id, branch_id, closed_at=clock.now() - 91 * DAY)

    run_retention(seeded_db, clock.now())
    assert scalar(seeded_db, "SELECT count(*) FROM handoff_messages") == 0
    row_summary = scalar(seeded_db, "SELECT summary FROM handoffs")
    assert row_summary is None
    assert scalar(seeded_db, "SELECT outcome FROM handoffs") == "resolved"


@pytest.mark.usefixtures("seeded_db")
def test_prv_13_deletion_clears_ticket_text_for_closed_and_open_tickets(client, sms, db, clock):
    _patient_with_everything(db, clock)

    _request_deletion(client, sms)

    assert scalar(db, "SELECT count(*) FROM handoff_messages") == 0
    assert scalar(db, "SELECT count(*) FROM handoffs WHERE summary IS NOT NULL") == 0
    # Metadata stays, and the open ticket is closed so nobody works a deleted account. The only
    # open ticket left is the front-desk placeholder for the kept future appointment.
    assert scalar(db, "SELECT count(*) FROM handoffs") == 3
    open_reasons = "SELECT reason_code FROM handoffs WHERE status <> 'closed'"
    with db.connect() as conn:
        assert conn.execute(text(open_reasons)).scalars().all() == ["deletion_requested"]


def test_prv_14_otp_log_older_than_30_days_is_purged(seeded_db, clock):
    with seeded_db.begin() as conn:
        for age in (31, 29):
            conn.execute(
                text(
                    "INSERT INTO otp_requests (phone_hash, ip_hash, nonce, code_hash, "
                    "requested_at, expires_at) VALUES ('p', 'i', 'n', 'c', :t, :t)"
                ),
                {"t": clock.now() - age * DAY},
            )
    assert run_retention(seeded_db, clock.now())["otp_request_log"] == 1
    assert scalar(seeded_db, "SELECT count(*) FROM otp_requests") == 1


def test_prv_15_expired_pending_action_is_purged_after_24_hours(seeded_db, clock):
    with seeded_db.begin() as conn:
        account_id, profile_id = make_account(conn)
        doctor_id, service_id, _b = first_doctor_and_service(conn)
        start = clock.now() + 5 * DAY
        make_pending_booking(
            conn,
            account_id=account_id,
            profile_id=profile_id,
            doctor_id=doctor_id,
            service_id=service_id,
            start_at=start,
            end_at=start + timedelta(minutes=30),
            expires_at=clock.now() - timedelta(hours=25),
        )
    assert run_retention(seeded_db, clock.now())["expired_pending_action"] == 1


def test_prv_16_outage_records_and_urgent_counters_go_after_three_years(seeded_db, clock):
    old, fresh = clock.now() - (3 * 365 + 1) * DAY, clock.now() - (3 * 365 - 1) * DAY
    with seeded_db.begin() as conn:
        for started in (old, fresh):
            conn.execute(
                text(
                    "INSERT INTO outage_records (kind, started_at, ended_at) "
                    "VALUES ('urgent_classifier', :s, :s)"
                ),
                {"s": started},
            )
            conn.execute(
                text(
                    "INSERT INTO anonymous_urgent_counts (day, branch_id, stage, count) "
                    "VALUES (:d, NULL, 'keyword', 2)"
                ),
                {"d": started.date()},
            )

    assert run_retention(seeded_db, clock.now())["operational_record"] == 2
    assert scalar(seeded_db, "SELECT count(*) FROM outage_records") == 1
    assert scalar(seeded_db, "SELECT count(*) FROM anonymous_urgent_counts") == 1


# ---------------------------------------------------------------------------------------------
# Confirmed future appointments are kept on deletion (captain decision): staff handle them by hand
# ---------------------------------------------------------------------------------------------

PLACEHOLDER = "Deletion requested, handle manually"


def _two_branch_patient(db, clock):
    """One account with a future appointment at each of two branches and one past visit."""
    from tests.factories import make_branch

    with db.begin() as conn:
        account_id, profile_id = make_account(conn, PHONE_B)
        doctor_id, service_id, first_branch = first_doctor_and_service(conn)
        other_branch = make_branch(conn, "Second Branch")
        future_here = make_appointment(
            conn, account_id=account_id, profile_id=profile_id, start_at=clock.now() + 3 * DAY
        )
        future_there = make_appointment(
            conn,
            account_id=account_id,
            profile_id=profile_id,
            start_at=clock.now() + 4 * DAY,
            branch_id=other_branch,
        )
        make_appointment(
            conn, account_id=account_id, profile_id=profile_id, start_at=clock.now() - 3 * DAY
        )
    return first_branch, other_branch, future_here, future_there


def _staff_inbox(client, db, settings, clock, branch_id):
    from tests.test_handoffs import staff_for

    headers = staff_for(db, settings, client, clock, branch_id)
    response = client.get("/staff/handoffs", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["handoffs"], headers


@pytest.mark.usefixtures("seeded_db")
def test_kept_future_appointments_show_staff_a_placeholder_at_their_own_branch(
    client, sms, db, clock, settings
):
    first, other, future_here, future_there = _two_branch_patient(db, clock)

    _request_deletion(client, sms)

    here, _ = _staff_inbox(client, db, settings, clock, first)
    there, _ = _staff_inbox(client, db, settings, clock, other)
    assert [(h["appointment_id"], h["placeholder"]) for h in here] == [(future_here, PLACEHOLDER)]
    assert [(h["appointment_id"], h["placeholder"]) for h in there] == [(future_there, PLACEHOLDER)]
    assert all(h["reason_code"] == "deletion_requested" for h in here + there)
    # The past visit gets none, and the list carries no name, phone or text.
    assert PHONE_B not in str(here + there)


@pytest.mark.usefixtures("seeded_db")
def test_the_front_desk_notice_leaves_no_phone_or_text_in_the_audit_or_the_ticket(
    client, sms, db, clock
):
    _two_branch_patient(db, clock)

    _request_deletion(client, sms)

    assert scalar(db, "SELECT count(*) FROM handoffs WHERE reason_code = 'deletion_requested'") == 2
    assert scalar(db, "SELECT count(*) FROM handoffs WHERE summary IS NOT NULL") == 0
    dump = scalar(
        db, "SELECT coalesce(string_agg(coalesce(after::text, ''), ''), '') FROM audit_log"
    )
    assert PHONE_B not in dump


@pytest.mark.usefixtures("seeded_db")
def test_the_confirmation_says_upcoming_appointments_remain_and_reminders_stop(
    client, sms, db, clock
):
    _two_branch_patient(db, clock)

    body = _request_deletion(client, sms).json()

    assert body["upcoming_appointments_kept"] == 2
    assert "upcoming appointments remain" in body["message"].lower()
    assert "reminders" in body["message"].lower() and "stopped" in body["message"].lower()


@pytest.mark.usefixtures("seeded_db")
def test_the_confirmation_makes_no_such_claim_when_there_is_nothing_upcoming(
    client, sms, db, clock
):
    with db.begin() as conn:
        make_account(conn, PHONE_B)

    body = _request_deletion(client, sms).json()

    assert body["upcoming_appointments_kept"] == 0
    assert "remain" not in body["message"].lower()
    assert scalar(db, "SELECT count(*) FROM handoffs") == 0


@pytest.mark.usefixtures("seeded_db")
def test_the_placeholder_outlives_silence_and_closes_once_the_visit_has_passed(
    client, sms, db, clock
):
    first, _other, future_here, _there = _two_branch_patient(db, clock)
    _request_deletion(client, sms)

    clock.advance(hours=48)  # long past the 24-hour silence rule; the visits are still ahead
    close_silent_handoffs(db, clock.now())
    open_now = scalar(db, "SELECT count(*) FROM handoffs WHERE status <> 'closed'")
    assert open_now == 2

    clock.advance(days=5)  # both visits are over
    close_silent_handoffs(db, clock.now())
    assert scalar(db, "SELECT count(*) FROM handoffs WHERE status <> 'closed'") == 0
    assert future_here  # the appointment rows themselves stay until their own retention ends
    assert scalar(db, "SELECT count(*) FROM appointments") == 3


@pytest.mark.usefixtures("seeded_db")
def test_a_system_closure_of_a_deletion_placeholder_writes_a_minimal_audit_row(
    client, sms, db, clock
):
    _patient_with_everything(db, clock)
    _request_deletion(client, sms)
    clock.advance(days=30)  # the kept appointment is over

    assert close_silent_handoffs(db, clock.now()) >= 1

    entries = audit_rows(db, "handoff.auto_close")
    placeholder = scalar(
        db, "SELECT id FROM handoffs WHERE reason_code = 'deletion_requested' AND status = 'closed'"
    )
    [entry] = [e for e in entries if e.entity_id == str(placeholder)]
    assert entry.actor == "system" and entry.entity == "handoff"
    assert entry.after == {"outcome": "appointment_over"}
    assert PHONE_B not in str(entry.after)
