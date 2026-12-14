"""The local scripted assistant (issue #125): a labelled, key-free chat for a local server.

``ASSISTANT_MODE=local-scripted`` refuses to start outside ENVIRONMENT=local. In local it wires a
scripted model and a keyword urgency classifier so ``/assistant/turn`` answers without a key.
"""

import json
from datetime import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.auth.sessions import create_session
from app.clock import FakeClock
from app.config import Settings
from app.main import app_factory, create_app
from app.notifications.sms import FakeSmsProvider
from tests.conftest import START_OF_TEST_TIME, TEST_DATABASE_URL, TEST_REDIS_URL
from tests.factories import (
    make_account,
    make_branch,
    make_doctor,
    make_service,
    make_shift,
    make_specialty,
)

LABEL = "local scripted mode"
PHONE = "+910000007811"


def local_settings(**overrides) -> Settings:
    return Settings(
        environment="local",
        database_url=TEST_DATABASE_URL,
        redis_url=TEST_REDIS_URL,
        assistant_mode="local-scripted",
        **overrides,
    )


def events(response) -> list[dict]:
    return [json.loads(line) for line in response.text.splitlines() if line]


@pytest.fixture
def clinic(db):
    with db.begin() as conn:
        branch = make_branch(conn)
        specialty = make_specialty(conn)
        service = make_service(conn, specialty, duration_min=30)
        morning = make_shift(conn, "Morning", time(6, 0), time(14, 0))
        make_doctor(
            conn, branch_id=branch, specialty_id=specialty, shift_id=morning, service_ids=[service]
        )
        account_id, _ = make_account(conn, PHONE)
    return branch, account_id


@pytest.fixture
def local_client(clinic, redis_client):
    clock = FakeClock(START_OF_TEST_TIME)
    app = create_app(settings=local_settings(), clock=clock, sms=FakeSmsProvider(clock))
    with TestClient(app) as client:
        yield client, app, clinic
    # Healthy turns queue an outage close on a background thread; let it land before the
    # fixture truncates the tables, or its UPDATE deadlocks with the TRUNCATE.
    app.state.prescreen_storage._primary.flush()


@pytest.mark.parametrize("environment", ["test", "staging", "production"])
def test_it_refuses_to_start_outside_local(environment):
    with pytest.raises(ValidationError, match="local"):
        Settings(environment=environment, assistant_mode="local-scripted")


def test_the_server_entry_point_refuses_too(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("ASSISTANT_MODE", "local-scripted")
    with pytest.raises(ValidationError, match="local"):
        app_factory()


def test_an_unknown_mode_is_rejected():
    with pytest.raises(ValidationError):
        Settings(environment="local", assistant_mode="something-else")


def test_by_default_nothing_is_wired_and_the_chat_is_unavailable(db, redis_client, clinic):
    app = create_app(
        settings=Settings(
            environment="local", database_url=TEST_DATABASE_URL, redis_url=TEST_REDIS_URL
        )
    )
    assert app.state.assistant_model is None
    with TestClient(app) as client:
        response = client.post("/assistant/turn", json={"message": "hi", "branch_id": clinic[0]})
    assert response.status_code == 503


def test_an_anonymous_question_gets_a_labelled_scripted_answer(local_client):
    client, _, (branch, _) = local_client
    response = client.post("/assistant/turn", json={"message": "hello", "branch_id": branch})
    assert response.status_code == 200
    texts = [e["delta"] for e in events(response) if e["type"] == "text"]
    assert texts and all(LABEL in t.lower() for t in texts)


def test_urgent_words_still_show_emergency_guidance(local_client):
    client, _, (branch, _) = local_client
    response = client.post(
        "/assistant/turn", json={"message": "I have chest pain", "branch_id": branch}
    )
    assert any(e["type"] == "emergency" for e in events(response))


def test_a_signed_in_patient_can_ask_to_book_and_gets_a_held_card_to_confirm(local_client):
    client, app, (branch, account_id) = local_client
    with app.state.engine.begin() as conn:
        token, _, _ = create_session(conn, account_id, app.state.clock.now())
    response = client.post(
        "/assistant/turn",
        json={"message": "I want to book an appointment", "branch_id": branch},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    seen = events(response)
    assert any(e["type"] == "ui" and e["component"]["type"] == "appointment" for e in seen)
    texts = " ".join(e["delta"] for e in seen if e["type"] == "text").lower()
    assert LABEL in texts
    assert "confirm" in texts


def test_a_booking_ask_without_signing_in_asks_for_verification(local_client):
    client, _, (branch, _) = local_client
    response = client.post(
        "/assistant/turn", json={"message": "please book me a visit", "branch_id": branch}
    )
    seen = events(response)
    assert any(e["type"] == "otp_required" for e in seen) or any(
        "verify" in e.get("delta", "").lower() for e in seen
    )


def test_an_explicit_model_is_never_replaced(clinic, redis_client):
    sentinel = object()
    app = create_app(settings=local_settings(), assistant_model=sentinel)
    assert app.state.assistant_model is sentinel
