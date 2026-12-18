"""Demo logins for a local run: ``python -m seed.dev_users`` (issue #125).

Local only. It refuses to run unless ENVIRONMENT=local, and the app never imports it, so no
server can create these accounts. It makes one staff user, one admin and a few verified patient
accounts with FIXED, INVENTED demo credentials (published in docs/running-locally.md), so they
mean nothing anywhere else. Run ``python -m seed.load`` first (it needs the demo branches).

    python -m seed.dev_users              create or refresh the accounts, print the logins
    python -m seed.dev_users code staff   print the current authenticator code for the staff user
    python -m seed.dev_users code admin   the same for the admin

It is safe to run again: it creates nothing twice, prints the same secrets, and clears a lockout.
It prints no phone numbers or names.
"""

import sys
from datetime import UTC, datetime

from cryptography.fernet import InvalidToken
from sqlalchemy import Engine, text

from app.auth.secret_box import SecretBox
from app.auth.staff import create_staff_user
from app.auth.totp import code_at
from app.config import Settings
from app.db import make_engine

STAFF_EMAIL = "staff@clinic.invalid"
ADMIN_EMAIL = "admin@clinic.invalid"
DEMO_PASSWORD = "demo-password-123"  # invented; local only
PATIENT_PHONES = ["+910000007001", "+910000007002", "+910000007003"]
# (phone index, profile label stored as the name, relationship, date of birth, is a minor)
PROFILES = [
    (0, "Demo Patient One", "self", "1990-01-15", False),
    (0, "Demo Child One", "child", "2018-06-01", True),
    (1, "Demo Patient Two", "self", "1985-09-30", False),
    (2, "Demo Patient Three", "self", "1975-03-12", False),
]


def _secret(conn, settings: Settings, email: str) -> str | None:
    stored = conn.execute(
        text("SELECT mfa_secret FROM users WHERE email = :e"), {"e": email}
    ).scalar_one_or_none()
    return SecretBox(settings.mfa_encryption_key).decrypt(stored) if stored else None


def totp_secret_for(engine: Engine, settings: Settings, email: str) -> str | None:
    with engine.connect() as conn:
        return _secret(conn, settings, email)


def _ensure_staff(conn, settings: Settings, role: str, email: str, branch_id: int | None) -> str:
    existing = _secret(conn, settings, email)
    if existing is not None:
        conn.execute(
            text("UPDATE users SET failed_logins = 0, locked_until = NULL WHERE email = :e"),
            {"e": email},
        )
        return existing
    return create_staff_user(
        conn, settings, role=role, email=email, password=DEMO_PASSWORD, branch_id=branch_id
    ).totp_secret


def _ensure_patients(conn, now: datetime) -> None:
    accounts: dict[int, int] = {}
    for i, phone in enumerate(PATIENT_PHONES):
        found = conn.execute(
            text("SELECT id FROM patient_accounts WHERE phone = :p"), {"p": phone}
        ).scalar_one_or_none()
        if found is None:
            user_id = conn.execute(
                text("INSERT INTO users (role, phone) VALUES ('patient', :p) RETURNING id"),
                {"p": phone},
            ).scalar_one()
            found = conn.execute(
                text(
                    "INSERT INTO patient_accounts (user_id, phone, verified) "
                    "VALUES (:u, :p, true) RETURNING id"
                ),
                {"u": user_id, "p": phone},
            ).scalar_one()
        accounts[i] = found
    for index, name, relationship, born, minor in PROFILES:
        if conn.execute(
            text("SELECT 1 FROM patient_profiles WHERE account_id = :a AND name = :n"),
            {"a": accounts[index], "n": name},
        ).first():
            continue
        conn.execute(
            text(
                "INSERT INTO patient_profiles "
                "(account_id, name, relationship, is_minor, date_of_birth, guardian_consent_at) "
                "VALUES (:a, :n, :r, :m, :d, :c)"
            ),
            {
                "a": accounts[index],
                "n": name,
                "r": relationship,
                "m": minor,
                "d": born,
                "c": now if minor else None,
            },
        )


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


KEY_MISMATCH = (
    "The stored authenticator secret was made with a different MFA_ENCRYPTION_KEY; "
    "use the same key as the backend, or reset the local database."
)


def main(argv: list[str], settings: Settings | None = None) -> int:
    try:
        return _run(argv, settings or Settings())
    except InvalidToken:
        # One plain line: no traceback, and nothing about the key, the secret or the value.
        return _fail(KEY_MISMATCH)


def _run(argv: list[str], settings: Settings) -> int:
    if settings.environment != "local":
        return _fail(
            "seed.dev_users creates accounts with published demo passwords, so it runs only "
            f"with ENVIRONMENT=local (this is {settings.environment}). Nothing was changed."
        )
    engine = make_engine(settings)

    if len(argv) == 2 and argv[0] == "code":
        email = {"staff": STAFF_EMAIL, "admin": ADMIN_EMAIL}.get(argv[1])
        secret = totp_secret_for(engine, settings, email) if email else None
        if secret is None:
            return _fail("usage: python -m seed.dev_users code staff|admin (run it once first)")
        print(code_at(secret, datetime.now(UTC)))
        return 0
    if argv:
        return _fail("usage: python -m seed.dev_users [code staff|admin]")

    with engine.begin() as conn:
        branch = conn.execute(
            text("SELECT id FROM branches ORDER BY id LIMIT 1")
        ).scalar_one_or_none()
        if branch is None:
            return _fail("No clinic data yet. Run `python -m seed.load` first.")
        staff_secret = _ensure_staff(conn, settings, "staff", STAFF_EMAIL, branch)
        admin_secret = _ensure_staff(conn, settings, "admin", ADMIN_EMAIL, None)
        _ensure_patients(conn, datetime.now(UTC))

    print("Local demo logins (invented; never use these anywhere else)")
    print(f"  staff   {STAFF_EMAIL}  password {DEMO_PASSWORD}  authenticator secret {staff_secret}")
    print(f"  admin   {ADMIN_EMAIL}  password {DEMO_PASSWORD}  authenticator secret {admin_secret}")
    print(
        f"  patients: {len(PATIENT_PHONES)} verified demo accounts "
        "(phones in docs/running-locally.md)"
    )
    print("Current authenticator code (the login accepts each code once):")
    print("  python -m seed.dev_users code staff")
    print("  python -m seed.dev_users code admin")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
