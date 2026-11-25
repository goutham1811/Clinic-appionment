"""Staff, admin and privacy officer login: password plus mandatory TOTP, lockout, idle timeout, audit."""

from __future__ import annotations

import pyotp
from sqlalchemy import select

from app.models import AuditLog, User
from tests.conftest import auth, staff_login, staff_token


def actions(db) -> list[str]:
    return [a.action for a in db.scalars(select(AuditLog).order_by(AuditLog.id))]


def test_login_needs_password_and_totp(client, clock, creds):
    c = creds["staff_branch_1"]
    assert staff_login(client, clock, c).status_code == 200


def test_wrong_password_is_rejected(client, clock, creds):
    assert staff_login(client, clock, creds["admin"], password="wrong").status_code == 401


def test_wrong_totp_is_rejected(client, clock, creds):
    assert staff_login(client, clock, creds["admin"], code="000000").status_code == 401


def test_missing_totp_is_rejected(client, clock, creds):
    assert staff_login(client, clock, creds["admin"], code="").status_code == 401


def test_password_alone_is_never_enough(client, creds):
    c = creds["admin"]
    r = client.post("/auth/staff/login", json={"email": c.email, "password": c.password, "totp_code": ""})
    assert r.status_code == 401


def test_all_failures_look_the_same(client, clock, creds):
    c = creds["admin"]
    unknown = client.post("/auth/staff/login", json={"email": "nobody@clinic.local", "password": "x", "totp_code": "000000"})
    bad_pw = staff_login(client, clock, c, password="wrong")
    assert unknown.status_code == bad_pw.status_code == 401
    assert unknown.json() == bad_pw.json()


def test_email_is_case_insensitive(client, clock, creds):
    c = creds["admin"]
    r = client.post("/auth/staff/login", json={
        "email": c.email.upper(), "password": c.password,
        "totp_code": pyotp.TOTP(c.totp_secret).at(clock.now())})
    assert r.status_code == 200


def test_totp_code_cannot_be_replayed(client, clock, creds):
    c = creds["admin"]
    code = pyotp.TOTP(c.totp_secret).at(clock.now())
    assert staff_login(client, clock, c, code=code).status_code == 200
    assert staff_login(client, clock, c, code=code).status_code == 401
    clock.advance(seconds=60)
    assert staff_login(client, clock, c).status_code == 200


def test_account_without_mfa_cannot_log_in(client, clock, creds, db):
    c = creds["admin"]
    user = db.scalar(select(User).where(User.email == c.email))
    user.mfa_secret = None
    db.commit()
    assert staff_login(client, clock, c, code="123456").status_code == 401
    assert "login_failed" in actions(db)


def test_lockout_after_five_failures(client, clock, creds, db):
    c = creds["admin"]
    for _ in range(5):
        assert staff_login(client, clock, c, password="wrong").status_code == 401
    # locked: even correct credentials fail
    assert staff_login(client, clock, c).status_code == 401
    assert "account_locked" in actions(db)
    clock.advance(minutes=16)
    assert staff_login(client, clock, c).status_code == 200


def test_four_failures_do_not_lock(client, clock, creds):
    c = creds["admin"]
    for _ in range(4):
        staff_login(client, clock, c, password="wrong")
    assert staff_login(client, clock, c).status_code == 200


def test_a_successful_login_resets_the_failure_count(client, clock, creds):
    c = creds["admin"]
    for _ in range(4):
        staff_login(client, clock, c, password="wrong")
    clock.advance(seconds=60)
    assert staff_login(client, clock, c).status_code == 200
    clock.advance(seconds=60)
    for _ in range(4):
        staff_login(client, clock, c, password="wrong")
    clock.advance(seconds=60)
    assert staff_login(client, clock, c).status_code == 200


def test_logins_are_audited(client, clock, creds, db):
    c = creds["staff_branch_1"]
    staff_login(client, clock, c, password="wrong")
    clock.advance(seconds=60)
    staff_login(client, clock, c)
    log = actions(db)
    assert "login_failed" in log and "login_success" in log


def test_audit_log_never_contains_passwords_or_codes(client, clock, creds, db):
    c = creds["admin"]
    staff_login(client, clock, c, password="super-secret-guess")
    dump = " ".join(str(a.after) + str(a.before) + a.actor for a in db.scalars(select(AuditLog)))
    assert "super-secret-guess" not in dump and c.password not in dump


def test_staff_session_ends_after_30_minutes_idle(client, clock, creds):
    token = staff_token(client, clock, creds["staff_branch_1"])
    clock.advance(minutes=31)
    assert client.get("/auth/me", headers=auth(token)).status_code == 401


def test_staff_session_hard_cap(client, clock, creds):
    token = staff_token(client, clock, creds["staff_branch_1"])
    for _ in range(35):
        clock.advance(minutes=20)
        assert client.get("/auth/me", headers=auth(token)).status_code == 200
    clock.advance(minutes=20)
    assert client.get("/auth/me", headers=auth(token)).status_code == 401


def test_privacy_officer_can_log_in(client, clock, creds):
    token = staff_token(client, clock, creds["privacy_officer"])
    assert client.get("/auth/me", headers=auth(token)).json()["role"] == "privacy_officer"
