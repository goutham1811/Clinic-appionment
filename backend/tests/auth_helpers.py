"""Helpers for the patient-login tests. Phones and emails are obvious fakes."""

import re
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi.testclient import TestClient

from app.main import create_app
from app.notifications.email import FakeEmailProvider

PHONE_A = "+910000000001"
PHONE_B = "+910000000002"


def phone(n: int) -> str:
    return f"+9100000{n:05d}"


@contextmanager
def make_client(settings, clock, sms, *, email=None, peer="203.0.113.7", **overrides) -> Iterator:
    """A test client with settings overrides, a chosen peer address and a fake email provider."""
    app = create_app(
        settings=settings.model_copy(update=overrides),
        clock=clock,
        sms=sms,
        email=email or FakeEmailProvider(clock),
    )
    with TestClient(app, client=(peer, 50000)) as test_client:
        yield test_client


def request_otp(client, phone_number: str, **kwargs):
    return client.post("/auth/otp/request", json={"phone": phone_number}, **kwargs)


def read_code(sms, phone_number: str) -> str:
    message = sms.last_to(phone_number)
    assert message is not None, "no SMS was sent"
    return re.search(r"\b(\d{6})\b", message.body).group(1)


def verify_otp(client, phone_number: str, code: str):
    return client.post("/auth/otp/verify", json={"phone": phone_number, "code": code})


def login(client, sms, phone_number: str = PHONE_A) -> dict:
    """Request and verify an OTP. Returns the verify response body."""
    assert request_otp(client, phone_number).status_code == 202
    response = verify_otp(client, phone_number, read_code(sms, phone_number))
    assert response.status_code == 200, response.text
    return response.json()


def bearer(session: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {session['session_token']}"}
