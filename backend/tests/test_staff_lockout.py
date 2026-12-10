"""AUTH-12, AUTH-20 to AUTH-27: staff lockout, unlock, alerts and break-glass (D39, D47)."""

from datetime import timedelta

import pytest
from sqlalchemy import text

from app.auth.staff import (
    BreakGlassRefused,
    SelfUnlockRefused,
    break_glass_unlock,
)
from app.auth.staff_sessions import StaffSession
from tests.staff_helpers import (
    attempt_login,
    audit_rows,
    bearer,
    fail_logins,
    login,
    make_staff,
    user_row,
    wrong_code,
)

LOCK = timedelta(minutes=15)
SESSION_URL = "/staff/auth/session"


def alerts(db):
    with db.connect() as conn:
        return conn.execute(
            text("SELECT kind, user_id, created_at FROM admin_alerts ORDER BY id")
        ).all()


def test_auth12_five_failures_lock_the_account_and_the_sixth_attempt_is_refused(
    client, db, settings, clock
):
    user = make_staff(db, settings)
    start = clock.now()
    # A mix of password and TOTP failures all count.
    for index in range(5):
        if index % 2:
            response = attempt_login(client, clock, user, code=wrong_code(user, clock))
        else:
            response = attempt_login(client, clock, user, password="not the password")
        assert response.status_code == 401
        clock.advance(seconds=1)
    row = user_row(db, user.id)
    assert row.failed_logins == 5 and row.locked_until == start + timedelta(seconds=4) + LOCK
    # Even with the right password and code, the sixth attempt is refused.
    refused = attempt_login(client, clock, user)
    assert refused.status_code == 401
    assert "session_token" not in refused.text


def test_four_failures_do_not_lock(client, db, settings, clock):
    user = make_staff(db, settings)
    fail_logins(client, clock, user, 4)
    assert user_row(db, user.id).locked_until is None
    assert attempt_login(client, clock, user).status_code == 200


def test_auth20_a_locked_account_unlocks_on_its_own_after_15_minutes(client, db, settings, clock):
    user = make_staff(db, settings)
    fail_logins(client, clock, user, 5)
    locked_at = clock.now()
    clock.advance(minutes=14, seconds=59)
    assert attempt_login(client, clock, user).status_code == 401
    clock.set(locked_at + LOCK)  # exactly 15 minutes after the lock
    assert attempt_login(client, clock, user).status_code == 200
    row = user_row(db, user.id)
    assert row.failed_logins == 0 and row.locked_until is None


def test_after_the_lock_ends_a_fresh_run_of_five_failures_is_needed(client, db, settings, clock):
    user = make_staff(db, settings)
    fail_logins(client, clock, user, 5)
    clock.advance(minutes=15)
    fail_logins(client, clock, user, 4)
    assert user_row(db, user.id).locked_until is None
    assert attempt_login(client, clock, user).status_code == 200


def test_auth21_a_locked_account_gets_the_same_error_as_any_failed_login(
    client, db, settings, clock
):
    user = make_staff(db, settings)
    ordinary = attempt_login(client, clock, user, password="not the password")
    fail_logins(client, clock, user, 4)  # the fifth failure above, so now locked
    locked_with_good_credentials = attempt_login(client, clock, user)
    locked_with_bad_password = attempt_login(client, clock, user, password="not the password")
    unknown = attempt_login(client, clock, user, email="nobody@example.invalid")
    for response in (locked_with_good_credentials, locked_with_bad_password, unknown):
        assert response.status_code == ordinary.status_code == 401
        assert response.json() == ordinary.json()
        assert response.headers.get("retry-after") is None
        assert "lock" not in response.text.lower()


def test_auth22_the_counter_resets_on_a_successful_login(client, db, settings, clock):
    user = make_staff(db, settings)
    fail_logins(client, clock, user, 4)
    assert user_row(db, user.id).failed_logins == 4
    assert attempt_login(client, clock, user).status_code == 200
    assert user_row(db, user.id).failed_logins == 0
    clock.advance(seconds=30)
    fail_logins(client, clock, user, 4)
    row = user_row(db, user.id)
    assert row.failed_logins == 4 and row.locked_until is None
    assert attempt_login(client, clock, user).status_code == 200


def test_auth24_attempts_while_locked_do_not_extend_the_lock_or_raise_the_counter(
    client, db, settings, clock
):
    user = make_staff(db, settings)
    fail_logins(client, clock, user, 5)
    locked_until = user_row(db, user.id).locked_until
    for minutes in (1, 5, 10, 14):
        clock.set(locked_until - LOCK + timedelta(minutes=minutes))
        assert attempt_login(client, clock, user, password="not the password").status_code == 401
        assert attempt_login(client, clock, user).status_code == 401  # correct credentials
        row = user_row(db, user.id)
        assert row.locked_until == locked_until and row.failed_logins == 5
    clock.set(locked_until)  # 15 minutes after the original lock, not after the last attempt
    assert attempt_login(client, clock, user).status_code == 200


def test_attempts_while_locked_are_still_audited(client, db, settings, clock):
    user = make_staff(db, settings)
    fail_logins(client, clock, user, 5)
    attempt_login(client, clock, user)
    rows = audit_rows(db, "staff.login")
    assert len(rows) == 6
    assert (rows[-1].after["result"], rows[-1].after["reason"]) == ("failed", "locked")


def test_auth25_a_lock_is_audited_and_raises_an_admin_alert(client, db, settings, clock):
    admin = make_staff(db, settings, role="admin", email="admin.one@example.invalid")
    user = make_staff(db, settings)
    fail_logins(client, clock, user, 4)
    assert audit_rows(db, "staff.account_locked") == [] and alerts(db) == []
    response = attempt_login(client, clock, user, password="not the password")
    assert response.status_code == 401
    assert response.json() == attempt_login(client, clock, user, email="x@example.invalid").json()

    (locked,) = audit_rows(db, "staff.account_locked")
    assert locked.actor == "system" and locked.entity_id == str(user.id)
    assert locked.after["locked_until"].startswith(
        (clock.now() + LOCK).strftime("%Y-%m-%dT%H:%M:%S")
    )
    ((kind, user_id, created),) = alerts(db)
    assert (kind, user_id, created) == ("account_locked", user.id, clock.now())
    assert client.app.state.metrics.get("staff_lockouts") == 1
    # The admin is told by email, with no name, address or password in the message.
    (mail,) = client.app.state.email.sent
    assert mail.to == admin.email
    assert user.email not in mail.body + mail.subject and "lock" in mail.body.lower()
    # Later failures while locked raise no second alert.
    attempt_login(client, clock, user)
    assert len(alerts(db)) == 1 and len(audit_rows(db, "staff.account_locked")) == 1


def test_an_admin_sees_alerts_and_other_roles_do_not(client, db, settings, clock):
    admin = make_staff(db, settings, role="admin")
    desk = make_staff(db, settings)
    target = make_staff(db, settings)
    fail_logins(client, clock, target, 5)
    clock.advance(seconds=30)
    admin_session, desk_session = login(client, clock, admin), login(client, clock, desk)
    listed = client.get("/staff/alerts", headers=bearer(admin_session))
    assert listed.status_code == 200
    (alert,) = listed.json()["alerts"]
    assert alert["kind"] == "account_locked" and alert["user_id"] == target.id
    assert client.get("/staff/alerts", headers=bearer(desk_session)).status_code == 403
    assert client.get("/staff/alerts").status_code == 401


def test_auth23_an_admin_unlocks_a_locked_staff_account_at_once(client, db, settings, clock):
    admin = make_staff(db, settings, role="admin")
    user = make_staff(db, settings)
    fail_logins(client, clock, user, 5)
    assert attempt_login(client, clock, user).status_code == 401
    admin_session = login(client, clock, admin)

    response = client.post(f"/staff/users/{user.id}/unlock", headers=bearer(admin_session))
    assert response.status_code == 200
    row = user_row(db, user.id)
    assert row.failed_logins == 0 and row.locked_until is None
    assert attempt_login(client, clock, user).status_code == 200  # still inside the 15 minutes

    (unlock,) = audit_rows(db, "staff.unlock")
    assert unlock.actor == f"user:{admin.id}" and unlock.entity_id == str(user.id)
    assert unlock.before["locked_until"] is not None and unlock.after["locked_until"] is None


def test_unlock_is_for_admins_only_and_needs_a_session(client, db, settings, clock):
    desk = make_staff(db, settings)
    officer = make_staff(db, settings, role="privacy_officer")
    victim = make_staff(db, settings)
    fail_logins(client, clock, victim, 5)
    clock.advance(seconds=30)
    url = f"/staff/users/{victim.id}/unlock"
    assert client.post(url).status_code == 401
    for user in (desk, officer):
        session = login(client, clock, user)
        assert client.post(url, headers=bearer(session)).status_code == 403
    assert user_row(db, victim.id).locked_until is not None
    assert audit_rows(db, "staff.unlock") == []


def test_unlocking_an_unknown_or_patient_account_is_not_found(client, db, settings, clock, sms):
    admin = make_staff(db, settings, role="admin")
    session = login(client, clock, admin)
    with db.begin() as conn:
        patient_id = conn.execute(
            text("INSERT INTO users (role, phone) VALUES ('patient', '+910000000001') RETURNING id")
        ).scalar_one()
    for user_id in (99999, patient_id):
        response = client.post(f"/staff/users/{user_id}/unlock", headers=bearer(session))
        assert response.status_code == 404


def test_auth26_an_admin_unlocks_another_admin_but_never_their_own_account(
    client, db, settings, clock
):
    first = make_staff(db, settings, role="admin")
    second = make_staff(db, settings, role="admin")
    first_session = login(client, clock, first)
    clock.advance(seconds=30)
    own = client.post(f"/staff/users/{first.id}/unlock", headers=bearer(first_session))
    assert own.status_code == 403
    assert audit_rows(db, "staff.unlock") == []

    second_session = login(client, clock, second)
    fail_logins(client, clock, second, 5)
    assert attempt_login(client, clock, second).status_code == 401  # second is locked
    assert client.get(SESSION_URL, headers=bearer(second_session)).status_code == 401
    actor = StaffSession(second_session["session_id"], second.id, "admin", None)
    with pytest.raises(SelfUnlockRefused):
        client.app.state.staff_auth.unlock(actor, second.id, clock.now())
    assert user_row(db, second.id).locked_until is not None

    other = client.post(f"/staff/users/{second.id}/unlock", headers=bearer(first_session))
    assert other.status_code == 200
    assert user_row(db, second.id).locked_until is None
    (unlock,) = audit_rows(db, "staff.unlock")
    assert unlock.actor == f"user:{first.id}" and unlock.entity_id == str(second.id)
    clock.advance(seconds=30)  # a TOTP code works once; the earlier login used this one
    assert attempt_login(client, clock, second).status_code == 200


def test_a_session_opened_before_the_lock_is_dead_after_five_failures(client, db, settings, clock):
    user = make_staff(db, settings)
    other = make_staff(db, settings)
    session = login(client, clock, user)
    other_session = login(client, clock, other)
    assert client.get(SESSION_URL, headers=bearer(session)).status_code == 200
    clock.advance(seconds=30)
    fail_logins(client, clock, user, 5)
    assert client.get(SESSION_URL, headers=bearer(session)).status_code == 401
    assert client.get(SESSION_URL, headers=bearer(other_session)).status_code == 200


def test_a_session_of_a_currently_locked_account_is_refused(client, db, settings, clock):
    user = make_staff(db, settings)
    session = login(client, clock, user)
    assert client.get(SESSION_URL, headers=bearer(session)).status_code == 200
    with db.begin() as conn:
        conn.execute(
            text("UPDATE users SET locked_until = :u WHERE id = :id"),
            {"u": clock.now() + LOCK, "id": user.id},
        )
    assert client.get(SESSION_URL, headers=bearer(session)).status_code == 401


def lock_admin(client, clock, admin):
    fail_logins(client, clock, admin, 5)
    assert attempt_login(client, clock, admin).status_code == 401


def test_auth27_the_privacy_officer_unlocks_the_last_admin_with_a_logged_reason(
    client, db, settings, clock
):
    admin = make_staff(db, settings, role="admin")
    officer = make_staff(db, settings, role="privacy_officer")
    lock_admin(client, clock, admin)
    clock.advance(seconds=30)
    session = login(client, clock, officer)
    url = f"/staff/users/{admin.id}/break-glass-unlock"

    short = {"reason": "too short to say why"[:19]}  # 19 characters: one under the minimum
    for body in ({}, {"reason": ""}, {"reason": "   "}, short):  # no real reason, no unlock
        assert client.post(url, json=body, headers=bearer(session)).status_code == 422
    assert user_row(db, admin.id).locked_until is not None

    reason = "Only admin locked out after a forgotten password; identity checked by phone."
    done = client.post(url, json={"reason": reason}, headers=bearer(session))
    assert done.status_code == 200
    assert user_row(db, admin.id).locked_until is None
    assert attempt_login(client, clock, admin).status_code == 200  # at once

    (entry,) = audit_rows(db, "staff.break_glass_unlock")
    assert entry.actor == f"user:{officer.id}" and entry.entity_id == str(admin.id)
    assert entry.after["reason"] == reason


def test_break_glass_is_refused_for_other_roles_and_for_accounts_that_are_not_the_last_admin(
    client, db, settings, clock
):
    admin = make_staff(db, settings, role="admin")
    other_admin = make_staff(db, settings, role="admin")
    desk = make_staff(db, settings)
    officer = make_staff(db, settings, role="privacy_officer")
    lock_admin(client, clock, admin)
    clock.advance(seconds=30)
    body = {"reason": "Locked out and cannot reach another admin."}
    url = f"/staff/users/{admin.id}/break-glass-unlock"

    for user in (desk, other_admin):  # a normal admin cannot use break-glass
        session = login(client, clock, user)
        assert client.post(url, json=body, headers=bearer(session)).status_code == 403
        clock.advance(seconds=30)
    # Another admin can sign in, so the normal unlock applies and break-glass is refused.
    officer_session = login(client, clock, officer)
    response = client.post(url, json=body, headers=bearer(officer_session))
    assert response.status_code == 409
    assert user_row(db, admin.id).locked_until is not None
    assert audit_rows(db, "staff.break_glass_unlock") == []


def test_break_glass_applies_to_admin_accounts_only(client, db, settings, clock):
    desk = make_staff(db, settings)
    officer = make_staff(db, settings, role="privacy_officer")
    lock_admin(client, clock, desk)
    clock.advance(seconds=30)
    session = login(client, clock, officer)
    response = client.post(
        f"/staff/users/{desk.id}/break-glass-unlock",
        json={"reason": "Wrong tool for a front desk account."},
        headers=bearer(session),
    )
    assert response.status_code == 409


def test_auth27_operations_can_run_the_break_glass_unlock_with_a_logged_reason(
    client, db, settings, clock
):
    admin = make_staff(db, settings, role="admin")
    lock_admin(client, clock, admin)
    with pytest.raises(BreakGlassRefused), db.begin() as conn:
        break_glass_unlock(
            conn, email=admin.email, actor="operations:on-call", reason=" ", now=clock.now()
        )
    with db.begin() as conn:
        break_glass_unlock(
            conn,
            email=admin.email,
            actor="operations:on-call",
            reason="Ticket 123: sole admin locked out.",
            now=clock.now(),
        )
    assert attempt_login(client, clock, admin).status_code == 200
    (entry,) = audit_rows(db, "staff.break_glass_unlock")
    assert entry.actor == "operations:on-call"
    assert entry.after["reason"] == "Ticket 123: sole admin locked out."


def test_simultaneous_failures_cannot_race_the_counter_or_the_lock(client, db, settings, clock):
    """Ten attempts at once: exactly five count, and the lock is set once."""
    from concurrent.futures import ThreadPoolExecutor

    from app.auth.staff import InvalidLogin

    user = make_staff(db, settings)
    service = client.app.state.staff_auth

    def attempt(_):
        try:
            service.login(user.email, "not the password", "000000", "203.0.113.9", clock.now())
        except InvalidLogin:
            pass

    with ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(attempt, range(10)))
    row = user_row(db, user.id)
    assert row.failed_logins == 5 and row.locked_until == clock.now() + LOCK
    assert len(audit_rows(db, "staff.account_locked")) == 1 and len(alerts(db)) == 1


def test_the_operations_command_unlocks_the_last_admin_and_logs_who_and_why(
    client, db, settings, clock, monkeypatch, capsys
):
    from app.auth.break_glass import main

    monkeypatch.setenv("DATABASE_URL", settings.database_url)
    admin = make_staff(db, settings, role="admin")
    lock_admin(client, clock, admin)
    base = ["--email", admin.email, "--operator", "on-call", "--reason"]

    assert main([*base, "  "]) == 1  # no reason, no unlock
    assert user_row(db, admin.id).locked_until is not None
    assert main([*base, "Ticket 123: sole admin locked out."]) == 0
    assert user_row(db, admin.id).locked_until is None
    (entry,) = audit_rows(db, "staff.break_glass_unlock")
    assert entry.actor == "operations:on-call"
    assert main(["--email", "nobody@example.invalid", "--operator", "x", "--reason", "y"]) == 1
    capsys.readouterr()


def test_the_operations_command_refuses_a_blank_operator(
    client, db, settings, clock, monkeypatch, capsys
):
    from app.auth.break_glass import main

    monkeypatch.setenv("DATABASE_URL", settings.database_url)
    admin = make_staff(db, settings, role="admin")
    lock_admin(client, clock, admin)

    assert main(["--email", admin.email, "--operator", "   ", "--reason", "Ticket 123"]) == 1
    assert "operator" in capsys.readouterr().err.lower()
    assert user_row(db, admin.id).locked_until is not None
    assert audit_rows(db, "staff.break_glass_unlock") == []


def test_a_break_glass_reason_needs_twenty_characters_after_trimming(db, settings, clock, client):
    admin = make_staff(db, settings, role="admin")
    lock_admin(client, clock, admin)
    for reason in ("Ticket 123", "  " + "x" * 19 + "  "):
        with pytest.raises(BreakGlassRefused) as refused, db.begin() as conn:
            break_glass_unlock(
                conn, email=admin.email, actor="operations:on-call", reason=reason, now=clock.now()
            )
        assert refused.value.code == "reason_too_short"
    assert user_row(db, admin.id).locked_until is not None
    with db.begin() as conn:
        break_glass_unlock(
            conn,
            email=admin.email,
            actor="operations:on-call",
            reason="x" * 20,
            now=clock.now(),
        )
    assert user_row(db, admin.id).locked_until is None


def test_the_break_glass_reason_field_tells_the_officer_not_to_paste_personal_data():
    from app.api.staff_auth import BreakGlassBody

    description = BreakGlassBody.model_json_schema()["properties"]["reason"]["description"]
    assert "personal data" in description and "20" in description
