"""A model on the developer's own computer: ``ASSISTANT_MODE=ollama``.

The captain's ask: switch the patient chat to a free model running in Ollama. It shares the NVIDIA
mode's adapter, so failure handling is covered in depth in ``test_nvidia_assistant.py``; here is
what differs, and that the shared part is wired in. The network transport is the same fake one.
"""

import json

import httpcore
import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import ollama_assistant
from app.clock import FakeClock
from app.config import Settings
from app.main import app_factory, create_app
from app.notifications.sms import FakeSmsProvider
from tests.conftest import START_OF_TEST_TIME, TEST_DATABASE_URL, TEST_REDIS_URL
from tests.factories import make_branch
from tests.test_nvidia_assistant import (
    QUESTION,
    UNAVAILABLE,
    FakeEndpoint,
    completion,
    events,
    failure_lines,
    no_real_network,  # noqa: F401  (an autouse fixture: no outside name resolves here either)
    raises,
    request_for,
    said,
)

DEFAULT_MODEL = "qwen3.5:4b"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)


@pytest.fixture
def endpoint(monkeypatch) -> FakeEndpoint:
    fake = FakeEndpoint()
    monkeypatch.setattr(
        httpx.HTTPTransport, "handle_request", lambda _, request: fake.handle(request)
    )
    return fake


def ollama_settings(**overrides) -> Settings:
    values = {
        "environment": "local",
        "database_url": TEST_DATABASE_URL,
        "redis_url": TEST_REDIS_URL,
        "assistant_mode": "ollama",
        **overrides,
    }
    return Settings(**values)


@pytest.fixture
def ask(endpoint, db, redis_client):
    with db.begin() as conn:
        branch = make_branch(conn)
    clock = FakeClock(START_OF_TEST_TIME)
    app = create_app(settings=ollama_settings(), clock=clock, sms=FakeSmsProvider(clock))
    with TestClient(app) as client:
        yield lambda: client.post(
            "/assistant/turn", json={"message": QUESTION, "branch_id": branch}
        )
    app.state.prescreen_storage._primary.flush()


@pytest.mark.parametrize("environment", ["test", "staging", "production"])
def test_it_is_refused_outside_local(environment):
    hosted = {  # everything else a hosted environment asks for, so only the mode is wrong
        "database_sslmode": "verify-full",
        "redis_url": "rediss://redis.invalid:6379/0",
        "slot_token_secret": "s" * 40,
        "auth_secret": "a" * 40,
        "mfa_encryption_key": "m" * 40,
    }
    assert ollama_settings(environment=environment, assistant_mode="", **hosted)
    with pytest.raises(ValidationError, match="ENVIRONMENT=local only"):
        ollama_settings(environment=environment, **hosted)


def test_a_question_is_screened_and_answered_on_this_computer_without_a_key(
    ask, endpoint, monkeypatch
):
    for name in ("NVIDIA_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(name, "secret-of-another-provider")
    response = ask()
    assert response.status_code == 200
    assert "Synthetic model answer." in said(response)
    assert not any(e["type"] == "emergency" for e in events(response))
    assert [endpoint.is_classifier(r) for r in endpoint.requests] == [True, False]
    for request in endpoint.requests:
        assert str(request.url) == "http://localhost:11434/v1/chat/completions"
        assert "secret-of-another-provider" not in str(request.headers)
        body = json.loads(request.content)
        assert body["model"] == DEFAULT_MODEL
        # Thinking would take minutes on a laptop and spend the output limit before any answer.
        assert body["reasoning_effort"] == "none"


def test_a_tool_call_from_the_local_model_is_read(endpoint):
    endpoint.chat = lambda: completion(tool=("list_my_profiles", {}))
    model, _ = ollama_assistant.build(DEFAULT_MODEL)
    (use,) = model.create(request_for()).tool_uses
    assert (use.name, use.input) == ("list_my_profiles", {})


def test_the_chosen_model_is_the_one_asked(endpoint, monkeypatch, db, redis_client):
    monkeypatch.setenv("ENVIRONMENT", "local")
    monkeypatch.setenv("ASSISTANT_MODE", "ollama")
    monkeypatch.setenv("OLLAMA_MODEL", "qwen2.5:7b")
    app_factory().state.assistant_model.create(request_for())
    assert json.loads(endpoint.requests[0].content)["model"] == "qwen2.5:7b"


# Ollama runs a "cloud" tag on its own servers, so the patient's words would leave the computer.
@pytest.mark.parametrize(
    "model", ["", "  ", "qwen3.5:cloud", "gpt-oss:120b-cloud", "qwen3.5:CLOUD", "qwen3.5:cloud "]
)
def test_an_empty_or_cloud_model_is_refused_at_startup(endpoint, model):
    with pytest.raises(ValidationError, match="OLLAMA_MODEL must"):
        ollama_settings(ollama_model=model)


def test_the_model_only_matters_in_this_mode():
    assert ollama_settings(assistant_mode="", ollama_model="qwen3.5:cloud")


def test_a_proxy_in_the_shell_never_gets_the_patients_words(monkeypatch):
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://proxy.invalid:3128")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    through_proxy = []

    def handle(transport, request):
        through_proxy.append(isinstance(transport._pool, httpcore.HTTPProxy))
        return completion("ok")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    model, _ = ollama_assistant.build(DEFAULT_MODEL)
    model.create(request_for())
    assert through_proxy == [False]


def test_a_local_model_gets_longer_to_answer_and_the_urgent_check_does_not(endpoint):
    model, classifier = ollama_assistant.build(DEFAULT_MODEL)
    model.create(request_for())
    classifier.is_urgent(QUESTION)
    assert [r.extensions["timeout"]["read"] for r in endpoint.requests] == [180.0, 2.0]


@pytest.mark.parametrize(
    ("failure", "logged_as"),
    [
        (raises(httpx.ConnectError("refused")), "connection_error"),  # Ollama is not running
        (lambda: httpx.Response(404, json={"error": {"message": "not found"}}), "http_404"),
    ],
    ids=["ollama not running", "model not pulled"],
)
def test_no_model_gives_the_safe_fallback_and_says_why_in_the_log(
    ask, endpoint, caplog, failure, logged_as
):
    endpoint.chat = endpoint.classify = failure
    response = ask()
    assert UNAVAILABLE in said(response)
    assert any(e["type"] == "emergency" for e in events(response))
    assert [line.split()[2] for line in failure_lines(caplog)] == [f"failure={logged_as}"] * 2
