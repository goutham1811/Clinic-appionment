"""Helpers for the staff and admin login tests. Emails and passwords are obvious fakes."""

import itertools
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import text

from app.auth.staff import create_staff_user
from app.auth.totp import code_at
from tests.factories import make_branch

PASSWORD = "correct horse battery staple"
WRONG_PASSWORD = "not the right password at all"
_counter = itertools.count(1)
CHEAP_SCRYPT = 2**4  # tests only: the stored hash records its own cost, so login still checks it


@dataclass(frozen=True)
class StaffUser:
    id: int
    role: str
    email: str
    password: str
    totp_secret: str
    branch_id: int | None


def make_staff(
    db, settings, *, role: str = "staff", email: str | None = None, branch_id: int | None = None
) -> StaffUser:
    """Create a staff, admin or privacy-officer account with a password and a TOTP secret."""
    email = email or f"{role}.{next(_counter)}@example.invalid"
    with db.begin() as conn:
        if role == "staff" and branch_id is None:
            branch_id = make_branch(conn, f"Branch for {email}")
        created = create_staff_user(
            conn,
            settings,
            role=role,
            email=email,
            password=PASSWORD,
            branch_id=branch_id,
            scrypt_n=CHEAP_SCRYPT,
        )
    return StaffUser(created.user_id, role, email, PASSWORD, created.totp_secret, branch_id)


def attempt_login(client, clock, user: StaffUser, *, password=None, code=None, email=None):
    """One login attempt. Defaults to the right password and the code for the current time."""
    return client.post(
        "/staff/auth/login",
        json={
            "email": email or user.email,
            "password": password if password is not None else user.password,
            "totp_code": code if code is not None else code_at(user.totp_secret, clock.now()),
        },
    )


def login(client, clock, user: StaffUser) -> dict:
    response = attempt_login(client, clock, user)
    assert response.status_code == 200, response.text
    return response.json()


def bearer(session: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {session['session_token']}"}


def wrong_code(user: StaffUser, clock) -> str:
    """A six-digit code that is not valid for the current time or its neighbours."""
    valid = {
        code_at(user.totp_secret, clock.now() + timedelta(seconds=30 * offset))
        for offset in range(-3, 4)
    }
    return next(f"{n:06d}" for n in range(1000) if f"{n:06d}" not in valid)


def user_row(db, user_id: int):
    with db.connect() as conn:
        return conn.execute(
            text("SELECT failed_logins, locked_until, last_login_at FROM users WHERE id = :i"),
            {"i": user_id},
        ).one()


def audit_rows(db, action: str | None = None):
    query = "SELECT actor, action, entity, entity_id, before, after, at FROM audit_log"
    params = {}
    if action:
        query += " WHERE action = :a"
        params["a"] = action
    with db.connect() as conn:
        return conn.execute(text(query + " ORDER BY id"), params).all()


def fail_logins(client, clock, user: StaffUser, times: int) -> None:
    for _ in range(times):
        assert attempt_login(client, clock, user, password="wrong password here").status_code == 401
