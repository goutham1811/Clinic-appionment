"""AUTH-10 to AUTH-14: staff and admin login (plan section 12, D21, D39).

Passwords, emails and TOTP secrets here are invented. Time only moves when a test moves it.
"""

import pytest
from sqlalchemy import text

from app.auth.crypto import hash_token
from app.auth.secret_box import SecretBox
from app.auth.staff import STAFF_ROLES, RoleNotAllowed, create_staff_user
from app.auth.totp import code_at
from tests.auth_helpers import login as patient_login
from tests.staff_helpers import (
    CHEAP_SCRYPT,
    PASSWORD,
    WRONG_PASSWORD,
    attempt_login,
    audit_rows,
    bearer,
    login,
    make_staff,
    user_row,
    wrong_code,
)

ROLES = ["staff", "admin", "privacy_officer"]


def session_count(db) -> int:
    with db.connect() as conn:
        return conn.execute(text("SELECT count(*) FROM staff_sessions")).scalar_one()


def test_auth10_a_password_alone_is_refused_until_a_valid_code_is_given(
    client, db, settings, clock
):
    user = make_staff(db, settings)
    password_only = client.post(
        "/staff/auth/login", json={"email": user.email, "password": user.password}
    )
    assert password_only.status_code in (401, 422)
    assert "session_token" not in password_only.text
    empty_code = attempt_login(client, clock, user, code="")
    assert empty_code.status_code in (401, 422)
    assert session_count(db) == 0

    ok = attempt_login(client, clock, user)
    assert ok.status_code == 200
    assert ok.json()["role"] == "staff"
    assert session_count(db) == 1


@pytest.mark.parametrize("role", ROLES)
def test_auth11_a_wrong_code_is_rejected_for_every_role(client, db, settings, clock, role):
    user = make_staff(db, settings, role=role)
    response = attempt_login(client, clock, user, code=wrong_code(user, clock))
    assert response.status_code == 401
    assert "session_token" not in response.text
    assert session_count(db) == 0


def test_a_wrong_password_with_a_valid_code_is_rejected(client, db, settings, clock):
    user = make_staff(db, settings)
    assert attempt_login(client, clock, user, password=WRONG_PASSWORD).status_code == 401
    assert session_count(db) == 0


def test_a_code_cannot_be_replayed(client, db, settings, clock):
    user = make_staff(db, settings)
    code = code_at(user.totp_secret, clock.now())
    assert attempt_login(client, clock, user, code=code).status_code == 200
    assert attempt_login(client, clock, user, code=code).status_code == 401
    clock.advance(seconds=30)  # the next code is fine
    assert attempt_login(client, clock, user).status_code == 200


def test_the_login_response_never_names_which_part_was_wrong(client, db, settings, clock):
    user = make_staff(db, settings)
    bad_password = attempt_login(client, clock, user, password=WRONG_PASSWORD)
    bad_code = attempt_login(client, clock, user, code=wrong_code(user, clock))
    unknown = attempt_login(client, clock, user, email="nobody@example.invalid")
    assert bad_password.status_code == bad_code.status_code == unknown.status_code == 401
    assert bad_password.json() == bad_code.json() == unknown.json()


def test_email_matching_ignores_case(client, db, settings, clock):
    user = make_staff(db, settings, email="Front.Desk@Example.Invalid")
    assert attempt_login(client, clock, user, email="front.desk@example.invalid").status_code == 200


def test_the_password_and_totp_secret_are_not_stored_in_the_clear(db, settings):
    user = make_staff(db, settings)
    with db.connect() as conn:
        row = conn.execute(
            text("SELECT password_hash, mfa_secret FROM users WHERE id = :i"), {"i": user.id}
        ).one()
    assert user.password not in row.password_hash
    assert user.totp_secret not in row.mfa_secret
    assert SecretBox(settings.mfa_encryption_key).decrypt(row.mfa_secret) == user.totp_secret


def test_auth13_a_staff_session_expires_after_30_idle_minutes(client, db, settings, clock):
    user = make_staff(db, settings)
    session = login(client, clock, user)
    clock.advance(minutes=29, seconds=59)
    assert client.get("/staff/auth/session", headers=bearer(session)).status_code == 200
    clock.advance(minutes=29)  # the idle timer slides with activity
    assert client.get("/staff/auth/session", headers=bearer(session)).status_code == 200
    clock.advance(minutes=30)
    expired = client.get("/staff/auth/session", headers=bearer(session))
    assert expired.status_code == 401
    assert expired.json()["detail"]["code"] == "session_expired"
    assert client.get("/staff/auth/session", headers=bearer(session)).status_code == 401


def test_an_idle_expired_staff_session_row_is_deleted(client, db, settings, clock):
    user = make_staff(db, settings)
    session = login(client, clock, user)
    clock.advance(minutes=31)
    assert client.get("/staff/auth/session", headers=bearer(session)).status_code == 401
    with db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM staff_sessions")).scalar_one() == 0


def test_a_staff_session_reports_who_is_signed_in(client, db, settings, clock):
    user = make_staff(db, settings, role="admin")
    session = login(client, clock, user)
    body = client.get("/staff/auth/session", headers=bearer(session)).json()
    assert body["role"] == "admin" and body["user_id"] == user.id


def test_staff_and_patient_sessions_do_not_open_each_others_routes(
    client, db, settings, clock, sms
):
    user = make_staff(db, settings)
    staff_session = login(client, clock, user)
    patient_session = patient_login(client, sms)
    assert client.get("/staff/auth/session").status_code == 401
    assert client.get("/staff/auth/session", headers=bearer(patient_session)).status_code == 401
    patient_headers = {"Authorization": f"Bearer {staff_session['session_token']}"}
    assert client.get("/auth/session", headers=patient_headers).status_code == 401


def test_session_tokens_are_stored_hashed(client, db, settings, clock):
    user = make_staff(db, settings)
    session = login(client, clock, user)
    with db.connect() as conn:
        stored = conn.execute(text("SELECT token_hash FROM staff_sessions")).scalar_one()
    assert stored == hash_token(session["session_token"])


def test_logout_ends_the_session_on_the_server(client, db, settings, clock):
    session = login(client, clock, make_staff(db, settings))
    assert client.post("/staff/auth/logout", headers=bearer(session)).status_code == 204
    assert session_count(db) == 0
    assert client.get("/staff/auth/session", headers=bearer(session)).status_code == 401
    assert client.post("/staff/auth/logout", headers=bearer(session)).status_code == 401


@pytest.mark.parametrize("role", STAFF_ROLES)
def test_every_staff_role_can_log_out(client, db, settings, clock, role):
    session = login(client, clock, make_staff(db, settings, role=role))
    assert client.post("/staff/auth/logout", headers=bearer(session)).status_code == 204
    assert session_count(db) == 0


def test_logout_leaves_other_sessions_open(client, db, settings, clock):
    user = make_staff(db, settings)
    first = login(client, clock, user)
    clock.advance(seconds=30)  # a code works once
    second = login(client, clock, user)
    colleague = login(client, clock, make_staff(db, settings))

    assert client.post("/staff/auth/logout", headers=bearer(first)).status_code == 204
    assert client.get("/staff/auth/session", headers=bearer(first)).status_code == 401
    assert client.get("/staff/auth/session", headers=bearer(second)).status_code == 200
    assert client.get("/staff/auth/session", headers=bearer(colleague)).status_code == 200


def test_logout_without_a_staff_session_is_refused(client, db, settings, clock, sms):
    login(client, clock, make_staff(db, settings))
    patient_session = patient_login(client, sms)
    assert client.post("/staff/auth/logout").status_code == 401
    unknown = {"Authorization": "Bearer not-a-real-token"}
    assert client.post("/staff/auth/logout", headers=unknown).status_code == 401
    assert client.post("/staff/auth/logout", headers=bearer(patient_session)).status_code == 401
    assert session_count(db) == 1
    assert audit_rows(db, "staff.logout") == []


def test_logout_is_audited_without_the_token(client, db, settings, clock):
    user = make_staff(db, settings)
    session = login(client, clock, user)
    client.post("/staff/auth/logout", headers=bearer(session))

    [row] = audit_rows(db, "staff.logout")
    assert row.actor == f"user:{user.id}" and row.at == clock.now()
    assert row.entity == "user" and row.entity_id == str(user.id)
    dump = str([tuple(map(str, r)) for r in audit_rows(db)])
    assert session["session_token"] not in dump
    assert hash_token(session["session_token"]) not in dump


def test_auth14_every_login_attempt_is_audited(client, db, settings, clock):
    user = make_staff(db, settings, role="admin")
    attempt_login(client, clock, user, password=WRONG_PASSWORD)
    attempt_login(client, clock, user, code=wrong_code(user, clock))
    attempt_login(client, clock, user, email="nobody@example.invalid")
    attempt_login(client, clock, user)

    rows = audit_rows(db, "staff.login")
    assert [row.after["result"] for row in rows] == ["failed", "failed", "failed", "success"]
    assert rows[0].actor == rows[3].actor == f"user:{user.id}"
    assert rows[0].entity == "user" and rows[0].entity_id == str(user.id)
    assert rows[2].entity_id is None  # an unknown email names no account
    assert all(row.at == clock.now() for row in rows)


def test_the_audit_reason_names_what_was_wrong(client, db, settings, clock):
    user = make_staff(db, settings)
    attempt_login(client, clock, user, password=WRONG_PASSWORD)
    attempt_login(client, clock, user, code=wrong_code(user, clock))
    attempt_login(client, clock, user, password=WRONG_PASSWORD, code=wrong_code(user, clock))

    reasons = [row.after["reason"] for row in audit_rows(db, "staff.login")]
    assert reasons == ["bad_password", "bad_code", "bad_password_and_code"]


def test_the_audit_log_holds_no_secrets_or_addresses(client, db, settings, clock):
    user = make_staff(db, settings)
    code = code_at(user.totp_secret, clock.now())
    attempt_login(client, clock, user, password=WRONG_PASSWORD, code=code)
    attempt_login(client, clock, user, email="someone.else@example.invalid")
    attempt_login(client, clock, user)
    dump = str([tuple(map(str, row)) for row in audit_rows(db)])
    for secret in (
        user.password,
        WRONG_PASSWORD,
        code,
        user.totp_secret,
        "someone.else",
        "testclient",
    ):
        assert secret not in dump
    assert user.email not in dump


def test_a_successful_login_records_the_time_and_resets_nothing_else(client, db, settings, clock):
    user = make_staff(db, settings)
    login(client, clock, user)
    row = user_row(db, user.id)
    assert row.last_login_at == clock.now() and row.failed_logins == 0 and row.locked_until is None


# ---- AUTH-18: no doctor login ----


@pytest.mark.parametrize("role", ["doctor", "patient", "root", ""])
def test_auth18_only_staff_admin_and_privacy_officer_accounts_can_be_created(db, settings, role):
    with pytest.raises(RoleNotAllowed), db.begin() as conn:
        create_staff_user(
            conn,
            settings,
            role=role,
            email="doctor@example.invalid",
            password=PASSWORD,
            scrypt_n=CHEAP_SCRYPT,
        )
    with db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM users")).scalar_one() == 0


def test_auth18_a_doctor_has_no_credentials_and_cannot_log_in(client, db, settings, clock):
    with db.connect() as conn:
        columns = set(
            conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'doctors'"
                )
            )
            .scalars()
            .all()
        )
    assert not columns & {"email", "password_hash", "mfa_secret", "phone", "user_id"}
    # A patient row (the only other kind with a phone) cannot be used for staff login either.
    with db.begin() as conn:
        conn.execute(
            text("INSERT INTO users (role, email) VALUES ('patient', 'p@example.invalid')")
        )
    ghost = make_staff(db, settings, email="ghost@example.invalid")
    assert attempt_login(client, clock, ghost, email="p@example.invalid").status_code == 401
    assert attempt_login(client, clock, ghost, email="doctor@example.invalid").status_code == 401


def test_a_staff_account_needs_a_branch_and_a_long_password(db, settings):
    with pytest.raises(ValueError, match="branch"), db.begin() as conn:
        create_staff_user(
            conn, settings, role="staff", email="a@example.invalid", password=PASSWORD
        )
    with pytest.raises(ValueError, match="password"), db.begin() as conn:
        create_staff_user(
            conn, settings, role="admin", email="b@example.invalid", password="too short"
        )


def spaced(code: str, sep: str = " ") -> str:
    return f"{code[:3]}{sep}{code[3:]}"


def forms(code: str) -> list[str]:
    return [code, spaced(code), spaced(code, "-")]


@pytest.mark.parametrize("sep", [" ", "-", " - "])
def test_a_code_typed_with_a_space_or_dash_between_the_digits_signs_in(
    client, db, settings, clock, sep
):
    user = make_staff(db, settings)
    code = spaced(code_at(user.totp_secret, clock.now()), sep)
    assert attempt_login(client, clock, user, code=code).status_code == 200


def test_a_wrong_code_with_a_space_gets_the_same_401_as_one_without(client, db, settings, clock):
    user = make_staff(db, settings)
    first, second, third = forms(wrong_code(user, clock))
    plain = attempt_login(client, clock, user, code=first)
    with_space = attempt_login(client, clock, user, code=second)
    with_dash = attempt_login(client, clock, user, code=third)
    assert plain.status_code == with_space.status_code == with_dash.status_code == 401
    assert plain.content == with_space.content == with_dash.content


def test_a_used_step_cannot_be_replayed_in_another_typed_form(client, db, settings, clock):
    user = make_staff(db, settings)
    code = code_at(user.totp_secret, clock.now())
    assert attempt_login(client, clock, user, code=spaced(code)).status_code == 200
    assert attempt_login(client, clock, user, code=code).status_code == 401
    assert attempt_login(client, clock, user, code=spaced(code, "-")).status_code == 401
    assert attempt_login(client, clock, user, code=spaced(code)).status_code == 401


@pytest.mark.parametrize("form", [1, 2])
def test_five_wrong_codes_typed_with_a_separator_lock_the_account(
    client, db, settings, clock, form
):
    user = make_staff(db, settings)
    wrong = forms(wrong_code(user, clock))[form]
    for _ in range(4):
        assert attempt_login(client, clock, user, code=wrong).status_code == 401
    assert user_row(db, user.id).locked_until is None
    assert attempt_login(client, clock, user, code=wrong).status_code == 401
    assert user_row(db, user.id).locked_until is not None
    assert attempt_login(client, clock, user).status_code == 401  # right code, still locked


@pytest.mark.parametrize(
    "typed",
    [
        "{a}\t{b}",
        "{a}\u00a0{b}",
        "{a}\u2013{b}",
        "{a}\u2014{b}",
        "{a}_{b}",
        "{a}.{b}",
    ],
)
def test_other_separators_are_refused_with_the_generic_401(client, db, settings, clock, typed):
    user = make_staff(db, settings)
    code = code_at(user.totp_secret, clock.now())
    response = attempt_login(client, clock, user, code=typed.format(a=code[:3], b=code[3:]))
    assert response.status_code == 401
    assert "session_token" not in response.text


def test_full_width_digits_are_refused(client, db, settings, clock):
    user = make_staff(db, settings)
    code = code_at(user.totp_secret, clock.now())
    full_width = "".join(chr(ord("0") + 0xFEE0 + int(d)) for d in code)
    assert attempt_login(client, clock, user, code=full_width).status_code == 401


def test_the_wrong_number_of_digits_is_refused_even_with_separators(client, db, settings, clock):
    user = make_staff(db, settings)
    code = code_at(user.totp_secret, clock.now())
    for typed in (f"{code[:2]} {code[2:5]}", f"{code[:3]} {code[3:]}0", f"{code[:3]} {code[3:5]}"):
        assert attempt_login(client, clock, user, code=typed).status_code == 401
    assert attempt_login(client, clock, user).status_code == 200  # the right code still works


def test_an_over_long_code_is_refused_before_it_is_cleaned(client, db, settings, clock):
    user = make_staff(db, settings)
    code = code_at(user.totp_secret, clock.now())
    padded = code[:3] + " " * 30 + code[3:]
    assert len(padded) > 32
    response = attempt_login(client, clock, user, code=padded)
    assert response.status_code == 422
    assert "session_token" not in response.text
    assert user_row(db, user.id).failed_logins == 0


def test_login_logs_and_audit_rows_never_hold_a_code(client, db, settings, clock, caplog):
    user = make_staff(db, settings)
    good = code_at(user.totp_secret, clock.now())
    wrong = wrong_code(user, clock)
    sent = set(forms(good) + forms(wrong))
    with caplog.at_level("DEBUG"):
        for typed in forms(wrong):
            assert attempt_login(client, clock, user, code=typed).status_code == 401
        assert attempt_login(client, clock, user, code=spaced(good)).status_code == 200
        # a damaged stored secret is the path that really logs during login
        other = make_staff(db, settings)
        with db.begin() as conn:
            conn.execute(
                text("UPDATE users SET mfa_secret = 'damaged' WHERE id = :id"), {"id": other.id}
            )
        for typed in forms(wrong_code(other, clock)) + forms(
            code_at(other.totp_secret, clock.now())
        ):
            assert attempt_login(client, clock, other, code=typed).status_code == 401
    sent |= set(forms(code_at(other.totp_secret, clock.now())) + forms(wrong_code(other, clock)))
    assert any("could not be decrypted" in r.getMessage() for r in caplog.records)
    for code in sent:
        assert code not in caplog.text
    audit_text = " ".join(repr(tuple(row)) for row in audit_rows(db))
    assert audit_rows(db)  # the attempts did write audit rows
    for code in sent:
        assert code not in audit_text
