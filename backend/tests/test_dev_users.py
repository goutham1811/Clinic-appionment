"""``python -m seed.dev_users`` (issue #125): demo logins for a local run.

It creates one staff user, one admin and a few patients with fixed, invented demo passwords. It
refuses to run unless ENVIRONMENT=local, and nothing in the app imports it.
"""

import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from app.auth.totp import code_at
from app.clock import FakeClock
from app.config import Settings
from app.main import create_app
from seed import dev_users
from tests.conftest import START_OF_TEST_TIME, TEST_DATABASE_URL, TEST_REDIS_URL

BACKEND = Path(__file__).resolve().parent.parent


@pytest.fixture
def env(monkeypatch):
    def set_env(environment: str) -> None:
        monkeypatch.setenv("ENVIRONMENT", environment)
        monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
        monkeypatch.setenv("REDIS_URL", TEST_REDIS_URL)

    return set_env


def count(db, sql: str) -> int:
    with db.connect() as conn:
        return conn.execute(text(sql)).scalar_one()


@pytest.mark.parametrize("environment", ["test", "staging", "production"])
def test_it_refuses_outside_local_and_writes_nothing(seeded_db, env, environment, capsys):
    env(environment)
    # hosted settings would fail on their own validation; either way nothing may be written
    code = dev_users.main([], settings=Settings.model_construct(environment=environment))
    assert code != 0
    assert "local" in capsys.readouterr().err.lower()
    assert count(seeded_db, "SELECT count(*) FROM users") == 0


def test_it_needs_the_demo_clinic_first(db, env, capsys):
    env("local")
    code = dev_users.main([])
    assert code != 0
    assert "seed.load" in capsys.readouterr().err
    assert count(db, "SELECT count(*) FROM users") == 0


def test_it_creates_one_staff_one_admin_and_a_few_patients(seeded_db, env, capsys):
    env("local")
    assert dev_users.main([]) == 0
    assert count(seeded_db, "SELECT count(*) FROM users WHERE role = 'staff'") == 1
    assert count(seeded_db, "SELECT count(*) FROM users WHERE role = 'admin'") == 1
    patients = count(seeded_db, "SELECT count(*) FROM patient_accounts WHERE verified")
    assert 2 <= patients <= 5
    assert count(seeded_db, "SELECT count(*) FROM patient_profiles") >= patients


def test_it_is_idempotent_and_keeps_the_same_secret(seeded_db, env, capsys):
    env("local")
    dev_users.main([])
    first = capsys.readouterr().out
    assert dev_users.main([]) == 0
    second = capsys.readouterr().out
    assert count(seeded_db, "SELECT count(*) FROM users WHERE role = 'staff'") == 1
    assert count(seeded_db, "SELECT count(*) FROM users WHERE role = 'admin'") == 1
    assert first == second  # same logins and the same authenticator secrets, printed again


def test_what_it_prints_signs_in_and_never_prints_phones_or_names(seeded_db, env, capsys):
    env("local")
    dev_users.main([])
    out = capsys.readouterr().out
    assert "python -m seed.dev_users code" in out
    for phone in dev_users.PATIENT_PHONES:
        assert phone not in out
    with seeded_db.connect() as conn:
        names = conn.execute(text("SELECT name FROM patient_profiles")).scalars().all()
    assert not any(name and name in out for name in names)

    settings = Settings(
        environment="test", database_url=TEST_DATABASE_URL, redis_url=TEST_REDIS_URL
    )
    clock = FakeClock(START_OF_TEST_TIME)
    app = create_app(settings=settings, clock=clock)
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        for email in (dev_users.STAFF_EMAIL, dev_users.ADMIN_EMAIL):
            secret = dev_users.totp_secret_for(seeded_db, settings, email)
            assert secret in out
            response = client.post(
                "/staff/auth/login",
                json={
                    "email": email,
                    "password": dev_users.DEMO_PASSWORD,
                    "totp_code": code_at(secret, clock.now()),
                },
            )
            assert response.status_code == 200, response.text
            clock.advance(minutes=1)  # a code is accepted once


def test_the_code_command_prints_the_current_code(seeded_db, env, capsys):
    env("local")
    dev_users.main([])
    capsys.readouterr()
    assert dev_users.main(["code", "staff"]) == 0
    out = capsys.readouterr().out.strip()
    assert len(out) == 6 and out.isdigit()


def test_the_demo_values_are_obviously_invented():
    assert dev_users.STAFF_EMAIL.endswith(".invalid") or dev_users.STAFF_EMAIL.endswith(".test")
    assert all(phone.startswith("+9100000") for phone in dev_users.PATIENT_PHONES)


def test_the_app_never_imports_it():
    probe = (
        "import sys, app.main; "
        "sys.exit(1 if any(m.startswith('seed.dev_users') for m in sys.modules) else 0)"
    )
    done = subprocess.run([sys.executable, "-c", probe], cwd=BACKEND, check=False)
    assert done.returncode == 0


MISMATCH_LINE = (
    "The stored authenticator secret was made with a different MFA_ENCRYPTION_KEY; "
    "use the same key as the backend, or reset the local database."
)


@pytest.mark.parametrize("argv", [[], ["code", "staff"], ["code", "admin"]])
def test_a_key_mismatch_prints_one_plain_line_and_exits_1(
    seeded_db, env, monkeypatch, capsys, argv
):
    env("local")
    dev_users.main([])
    first_settings_secret = dev_users.totp_secret_for(seeded_db, Settings(), dev_users.STAFF_EMAIL)
    capsys.readouterr()
    monkeypatch.setenv("MFA_ENCRYPTION_KEY", "a-different-invented-key-for-the-test")
    code = dev_users.main(argv)
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    lines = captured.err.strip().splitlines()
    assert lines == [MISMATCH_LINE]
    assert "Traceback" not in captured.err
    assert first_settings_secret not in captured.err
    assert "different-invented-key" not in captured.err
    assert dev_users.DEMO_PASSWORD not in captured.err
