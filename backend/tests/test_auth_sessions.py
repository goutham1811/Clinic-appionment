"""AUTH-06 to AUTH-09, AUTH-15 to AUTH-17: patient sessions (plan section 12, D6, D23, D31)."""

import json
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import text

from app.auth.deps import PatientSession, require_patient
from app.notifications.email import FakeEmailProvider
from tests.auth_helpers import PHONE_A, bearer, login, make_client, request_otp
from tests.factories import make_account


def test_auth06_a_session_idle_for_30_minutes_expires(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms) as client:
        session = login(client, sms)
        clock.advance(minutes=29, seconds=59)
        assert client.get("/auth/session", headers=bearer(session)).status_code == 200
        # The idle timer slides: another 29 minutes is fine.
        clock.advance(minutes=29)
        assert client.get("/auth/session", headers=bearer(session)).status_code == 200
        clock.advance(minutes=30)
        response = client.get("/auth/session", headers=bearer(session))
        assert response.status_code == 401
        assert response.json()["detail"]["code"] == "session_expired"
        # Still dead afterwards; the patient must verify again.
        assert client.get("/auth/session", headers=bearer(session)).status_code == 401


def test_auth07_an_active_session_ends_at_the_12_hour_hard_cap(
    settings, db, redis_client, clock, sms
):
    with make_client(settings, clock, sms) as client:
        session = login(client, sms)
        for _ in range(29):  # 29 * 24 minutes = 11h36, always active
            clock.advance(minutes=24)
            assert client.get("/auth/session", headers=bearer(session)).status_code == 200
        clock.advance(minutes=23, seconds=59)  # 11h59m59s after login
        assert client.get("/auth/session", headers=bearer(session)).status_code == 200
        clock.advance(seconds=1)  # exactly 12 hours
        response = client.get("/auth/session", headers=bearer(session))
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "session_expired"


def test_the_login_response_states_the_hard_cap_in_utc(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms) as client:
        session = login(client, sms)
    assert session["expires_at"] == (clock.now() + timedelta(hours=12)).isoformat().replace(
        "+00:00", "Z"
    )


def test_auth08_logging_in_again_starts_a_new_session_and_the_old_one_stays_dead(
    settings, db, redis_client, clock, sms
):
    with make_client(settings, clock, sms) as client:
        first = login(client, sms)
        clock.advance(minutes=31)
        assert client.get("/auth/session", headers=bearer(first)).status_code == 401
        second = login(client, sms)
        assert second["session_id"] != first["session_id"]
        assert second["session_token"] != first["session_token"]
        assert client.get("/auth/session", headers=bearer(first)).status_code == 401
        info = client.get("/auth/session", headers=bearer(second)).json()
    assert info["session_id"] == second["session_id"]


def test_auth09_there_is_no_remember_this_device_option_or_long_lived_token(
    settings, db, redis_client, clock, sms
):
    with make_client(settings, clock, sms) as client:
        schema = json.dumps(client.get("/openapi.json").json()).lower()
        assert "remember" not in schema and "refresh" not in schema
        request_otp(client, PHONE_A)
        from tests.auth_helpers import read_code

        response = client.post(
            "/auth/otp/verify",
            json={"phone": PHONE_A, "code": read_code(sms, PHONE_A), "remember_device": True},
        )
        assert response.status_code == 422  # unknown fields are refused, not honoured
        verified = client.post(
            "/auth/otp/verify", json={"phone": PHONE_A, "code": read_code(sms, PHONE_A)}
        )
    assert verified.status_code == 200
    assert "set-cookie" not in verified.headers
    assert set(verified.json()) == {"session_token", "session_id", "expires_at"}


def test_auth15_scheduling_routes_reject_a_missing_or_unknown_session(
    settings, db, redis_client, clock, sms
):
    """Every scheduling route depends on ``require_patient``; a request with no session fails."""
    router = APIRouter()

    @router.get("/_test/my-appointments")
    def my_appointments(patient: Annotated[PatientSession, Depends(require_patient)]) -> dict:
        return {"account_id": patient.account_id}

    with make_client(settings, clock, sms) as client:
        client.app.include_router(router)
        assert client.get("/_test/my-appointments").status_code == 401
        assert client.get("/auth/session").status_code == 401
        garbage = {"Authorization": "Bearer not-a-real-token"}
        assert client.get("/_test/my-appointments", headers=garbage).status_code == 401
        wrong_scheme = {"Authorization": "Basic abc"}
        assert client.get("/_test/my-appointments", headers=wrong_scheme).status_code == 401
        session = login(client, sms)
        ok = client.get("/_test/my-appointments", headers=bearer(session))
    assert ok.status_code == 200


def test_the_session_never_exposes_the_phone_or_a_name(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms) as client:
        session = login(client, sms)
        info = client.get("/auth/session", headers=bearer(session))
    assert PHONE_A not in info.text
    assert set(info.json()) == {"session_id", "account_id", "expires_at"}


def test_session_tokens_are_stored_hashed(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms) as client:
        session = login(client, sms)
    with db.connect() as conn:
        stored = conn.execute(text("SELECT token_hash FROM patient_sessions")).scalars().all()
    assert stored and session["session_token"] not in stored


def test_auth16_a_login_after_12_months_sends_a_notice_to_the_registered_email(
    settings, db, redis_client, clock, sms
):
    email = FakeEmailProvider(clock)
    with db.begin() as conn:
        account_id, _ = make_account(conn, PHONE_A)
        conn.execute(
            text(
                "UPDATE patient_accounts SET notice_email = 'notice@example.invalid', "
                "last_seen_at = :seen WHERE id = :id"
            ),
            {"seen": clock.now() - timedelta(days=366), "id": account_id},
        )
    with make_client(settings, clock, sms, email=email) as client:
        login(client, sms)
    assert [m.to for m in email.sent] == ["notice@example.invalid"]
    assert PHONE_A not in email.sent[0].body  # no phone, name or health detail in the notice


def test_a_login_within_12_months_sends_no_notice(settings, db, redis_client, clock, sms):
    email = FakeEmailProvider(clock)
    with db.begin() as conn:
        account_id, _ = make_account(conn, PHONE_A)
        conn.execute(
            text(
                "UPDATE patient_accounts SET notice_email = 'notice@example.invalid', "
                "last_seen_at = :seen WHERE id = :id"
            ),
            {"seen": clock.now() - timedelta(days=300), "id": account_id},
        )
    with make_client(settings, clock, sms, email=email) as client:
        login(client, sms)
    assert email.sent == []


def test_a_notice_is_sent_once_because_a_login_refreshes_last_seen(
    settings, db, redis_client, clock, sms
):
    email = FakeEmailProvider(clock)
    with db.begin() as conn:
        account_id, _ = make_account(conn, PHONE_A)
        conn.execute(
            text(
                "UPDATE patient_accounts SET notice_email = 'notice@example.invalid', "
                "last_seen_at = :seen WHERE id = :id"
            ),
            {"seen": clock.now() - timedelta(days=400), "id": account_id},
        )
    with make_client(settings, clock, sms, email=email) as client:
        login(client, sms)
        clock.advance(minutes=31)
        login(client, sms)
    assert len(email.sent) == 1


def test_auth17_a_dormant_account_with_no_email_logs_in_with_no_notice_and_no_error(
    settings, db, redis_client, clock, sms
):
    email = FakeEmailProvider(clock)
    with db.begin() as conn:
        account_id, _ = make_account(conn, PHONE_A)
        conn.execute(
            text("UPDATE patient_accounts SET last_seen_at = :seen WHERE id = :id"),
            {"seen": clock.now() - timedelta(days=400), "id": account_id},
        )
    with make_client(settings, clock, sms, email=email) as client:
        session = login(client, sms)
        assert client.get("/auth/session", headers=bearer(session)).status_code == 200
    assert email.sent == []


def test_a_failing_email_provider_never_blocks_the_login(settings, db, redis_client, clock, sms):
    class BrokenEmail:
        def send(self, to: str, subject: str, body: str) -> None:
            raise RuntimeError("mail server down")

    with db.begin() as conn:
        account_id, _ = make_account(conn, PHONE_A)
        conn.execute(
            text(
                "UPDATE patient_accounts SET notice_email = 'notice@example.invalid', "
                "last_seen_at = :seen WHERE id = :id"
            ),
            {"seen": clock.now() - timedelta(days=400), "id": account_id},
        )
    with make_client(settings, clock, sms, email=BrokenEmail()) as client:
        session = login(client, sms)
        assert client.get("/auth/session", headers=bearer(session)).status_code == 200
