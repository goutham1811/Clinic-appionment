"""Free models for local testing (issue #215): ``ASSISTANT_MODE=openrouter``.

It shares the NVIDIA mode's adapter, so the failure handling is covered in depth in
``test_nvidia_assistant.py``; here is what differs, and that the shared part is really wired in.
The network transport is the same fake one and the key is an invented one.
"""

import json
import logging

import httpx
import pytest
from assistant.model import ModelCallFailed
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import nvidia_assistant, openrouter_assistant
from app.clock import FakeClock
from app.config import Settings
from app.local_assistant import LocalScriptedModel
from app.main import app_factory, create_app
from app.notifications.sms import FakeSmsProvider
from tests.conftest import START_OF_TEST_TIME, TEST_DATABASE_URL, TEST_REDIS_URL
from tests.factories import make_branch
from tests.test_nvidia_assistant import (
    FAILURES,
    KEY,
    LOGGED_AS,
    QUESTION,
    UNAVAILABLE,
    FakeEndpoint,
    completion,
    database_dump,
    events,
    failure_lines,
    no_real_network,  # noqa: F401  (an autouse fixture: no outside name resolves here either)
    request_for,
    said,
)

DEFAULT_MODEL = "nvidia/nemotron-3.5-lightning:free"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in ("OPENROUTER_API_KEY", "OPENROUTER_MODEL", "NVIDIA_API_KEY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def endpoint(monkeypatch) -> FakeEndpoint:
    fake = FakeEndpoint()
    monkeypatch.setattr(
        httpx.HTTPTransport, "handle_request", lambda _, request: fake.handle(request)
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", KEY)
    return fake


def openrouter_settings(**overrides) -> Settings:
    values = {
        "environment": "local",
        "database_url": TEST_DATABASE_URL,
        "redis_url": TEST_REDIS_URL,
        "assistant_mode": "openrouter",
        **overrides,
    }
    return Settings(**values)


@pytest.fixture
def ask(endpoint, db, redis_client):
    with db.begin() as conn:
        branch = make_branch(conn)
    clock = FakeClock(START_OF_TEST_TIME)
    app = create_app(settings=openrouter_settings(), clock=clock, sms=FakeSmsProvider(clock))
    with TestClient(app) as client:
        yield lambda: client.post(
            "/assistant/turn", json={"message": QUESTION, "branch_id": branch}
        )
    app.state.prescreen_storage._primary.flush()


# ------------------------------------------------------------------------------ starting up


@pytest.mark.parametrize("value", [None, "", "   "])
def test_it_refuses_to_start_without_a_key_and_says_what_to_set(monkeypatch, value):
    if value is not None:
        monkeypatch.setenv("OPENROUTER_API_KEY", value)
    monkeypatch.setenv("NVIDIA_API_KEY", KEY)  # another provider's key is never used instead
    monkeypatch.setenv("ENVIRONMENT", "local")
    monkeypatch.setenv("ASSISTANT_MODE", "openrouter")
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY") as err:
        app_factory()
    assert KEY not in str(err.value)


@pytest.mark.parametrize("bad", ["secretpart one", "secretpart" * 40, "secretpart\u2019"])
def test_an_unusable_key_is_refused_without_showing_it(monkeypatch, bad):
    monkeypatch.setenv("OPENROUTER_API_KEY", bad)
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY") as err:
        create_app(settings=openrouter_settings())
    assert "secretpart" not in str(err.value)


def test_a_key_put_in_the_env_file_is_not_used(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(f"ASSISTANT_MODE=openrouter\nOPENROUTER_API_KEY={KEY}\n")
    settings = Settings(_env_file=env_file, environment="local")
    assert KEY not in repr(settings) and KEY not in settings.model_dump_json()
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY") as err:
        create_app(settings=settings)
    assert KEY not in str(err.value)


@pytest.mark.parametrize("environment", ["test", "staging", "production"])
def test_it_is_refused_outside_local_even_with_a_key(endpoint, environment):
    hosted = {  # everything else a hosted environment asks for, so only the mode is wrong
        "database_sslmode": "verify-full",
        "redis_url": "rediss://redis.invalid:6379/0",
        "slot_token_secret": "s" * 40,
        "auth_secret": "a" * 40,
        "mfa_encryption_key": "m" * 40,
    }
    assert openrouter_settings(environment=environment, assistant_mode="", **hosted)
    with pytest.raises(ValidationError, match="ENVIRONMENT=local only"):
        openrouter_settings(environment=environment, **hosted)


# ------------------------------------------------------------------------------ free models only


def test_the_default_model_is_a_free_one():
    assert openrouter_settings().openrouter_model == DEFAULT_MODEL


@pytest.mark.parametrize(
    "model",
    [
        "",
        ":free",
        "vendor/some-model",
        "vendor/some-model:nitro",
        "vendor/some-model:free ",
        "vendor/some-model:FREE",
        "vendor/some-model:free-trial",
        "vendor/some-model:free\n",
        "openrouter/auto",
        "vendor/paid-model,vendor/some-model:free",  # more than one model
        "vendor/some-model:online:free",  # a second variant: ":online" is a paid web search
        "vendor/some-model@preset/mine:free",  # a preset can bring paid settings
    ],
)
def test_a_model_that_is_not_free_is_refused_at_startup(endpoint, monkeypatch, model):
    monkeypatch.setenv("ENVIRONMENT", "local")
    monkeypatch.setenv("ASSISTANT_MODE", "openrouter")
    monkeypatch.setenv("OPENROUTER_MODEL", model)
    with pytest.raises(ValidationError, match="OPENROUTER_MODEL must .*':free'"):
        app_factory()
    assert endpoint.requests == []


def test_a_refused_model_is_not_shown_in_case_it_is_a_key(endpoint):
    with pytest.raises(ValidationError) as err:
        openrouter_settings(openrouter_model=KEY)
    assert KEY not in str(err.value)


def test_the_model_only_matters_in_this_mode():
    assert openrouter_settings(assistant_mode="", openrouter_model="vendor/some-model")


# ------------------------------------------------------------------------------ answering


def test_a_question_is_screened_and_answered_by_the_free_model(ask, endpoint):
    response = ask()
    assert response.status_code == 200
    assert "Synthetic model answer." in said(response)
    assert not any(e["type"] == "emergency" for e in events(response))
    assert [endpoint.is_classifier(r) for r in endpoint.requests] == [True, False]
    for request in endpoint.requests:
        assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
        assert request.headers["authorization"] == f"Bearer {KEY}"
        body = json.loads(request.content)
        assert body["model"] == DEFAULT_MODEL
        # Nothing that OpenRouter charges for on a free model: a fallback list or a plugin.
        assert set(body) <= {"model", "tools", "messages", "max_completion_tokens", "reasoning"}
        # The free model's thinking would spend the output limit before any answer.
        assert body["reasoning"] == {"enabled": False}


def test_the_chosen_free_model_is_the_one_asked(endpoint, db, redis_client):
    app = create_app(settings=openrouter_settings(openrouter_model="vendor/some-model:free"))
    app.state.assistant_model.create(request_for())
    assert json.loads(endpoint.requests[0].content)["model"] == "vendor/some-model:free"


def test_the_classifier_can_start_the_urgent_flow(ask, endpoint):
    endpoint.classify = lambda: completion(tool=("report_urgency", {"urgent": True}))
    assert any(e["type"] == "emergency" for e in events(ask()))
    assert all(endpoint.is_classifier(r) for r in endpoint.requests)


def test_the_timeouts_are_those_of_the_nvidia_mode(endpoint):
    for build in (
        lambda: nvidia_assistant.build(KEY),
        lambda: openrouter_assistant.build(KEY, DEFAULT_MODEL),
    ):
        model, classifier = build()
        model.create(request_for())
        classifier.is_urgent(QUESTION)
    timeouts = [r.extensions["timeout"]["read"] for r in endpoint.requests]
    assert timeouts == [30.0, 2.0, 30.0, 2.0]


# ------------------------------------------------------------------------------ failures


@pytest.mark.parametrize("failing", LOGGED_AS)
@pytest.mark.parametrize("caller", ["orchestrator", "classifier"])
def test_a_failed_call_logs_the_same_one_line(endpoint, caplog, monkeypatch, caller, failing):
    endpoint.chat = endpoint.classify = FAILURES[failing]
    ticks = iter([100.0, 102.34])
    monkeypatch.setattr(nvidia_assistant, "perf_counter", lambda: next(ticks))
    model, classifier = openrouter_assistant.build(KEY, DEFAULT_MODEL)
    with pytest.raises(ModelCallFailed):
        if caller == "classifier":
            classifier.is_urgent(QUESTION)
        else:
            model.create(request_for(QUESTION))
    assert failure_lines(caplog) == [
        f"model_call_failed caller={caller} failure={LOGGED_AS[failing]} elapsed_s=2.3"
    ]


PARTIAL = "The clinic is open from"


def error_in_a_200(code=429, *, top=False, **reply):
    """OpenRouter's documented errors inside a 200: in place of a reply, or beside part of one."""
    error = {"code": code, "message": f"{KEY} {QUESTION}"}
    if top:
        return httpx.Response(200, json={"error": error})
    body = json.loads(completion(**reply).content)
    body["choices"][0] |= {"finish_reason": "error"} | ({"error": error} if code else {})
    return httpx.Response(200, json=body)


VERDICT = ("report_urgency", {"urgent": False})
ERRORS_IN_A_200 = {
    "top level": (lambda: error_in_a_200(top=True), "http_429"),
    "partial text": (lambda: error_in_a_200(502, content=PARTIAL), "http_502"),
    "no text": (lambda: error_in_a_200(502, content=""), "http_502"),
    "tool call": (lambda: error_in_a_200(502, tool=VERDICT), "http_502"),
    "finish reason only": (lambda: error_in_a_200(None, tool=VERDICT), "ModelCallFailed"),
    "code is text": (lambda: error_in_a_200(KEY, content=PARTIAL), "ModelCallFailed"),
}


@pytest.mark.parametrize("shape", ERRORS_IN_A_200)
@pytest.mark.parametrize("caller", ["orchestrator", "classifier"])
def test_an_error_inside_a_200_is_a_failed_call_and_logs_its_code(endpoint, caplog, caller, shape):
    failure, logged_as = ERRORS_IN_A_200[shape]
    endpoint.chat = endpoint.classify = failure
    model, classifier = openrouter_assistant.build(KEY, DEFAULT_MODEL)
    with pytest.raises(ModelCallFailed) as err:
        if caller == "classifier":
            classifier.is_urgent(QUESTION)
        else:
            model.create(request_for(QUESTION))
    assert KEY not in str(err.value) and QUESTION not in str(err.value)
    (line,) = failure_lines(caplog)
    assert line.startswith(f"model_call_failed caller={caller} failure={logged_as} elapsed_s=")
    assert len(endpoint.requests) == 1


@pytest.mark.parametrize(
    "failure",
    [*FAILURES.values(), *(failure for failure, _ in ERRORS_IN_A_200.values())],
    ids=[*FAILURES, *ERRORS_IN_A_200],
)
def test_a_failure_is_safe_and_leaks_neither_key_nor_message(
    ask, endpoint, db, caplog, capfd, failure
):
    caplog.set_level(logging.DEBUG)  # the worst case: a debug root logger
    endpoint.chat = endpoint.classify = failure
    response = ask()
    assert response.status_code == 200
    assert UNAVAILABLE in said(response) and PARTIAL not in said(response)
    assert any(e["type"] == "emergency" for e in events(response))
    assert len(failure_lines(caplog)) == 2  # the urgent check and the chat
    printed = "".join(capfd.readouterr())
    logs = caplog.text + "".join(str(r.__dict__) for r in caplog.records) + printed
    stored = database_dump(db)
    for place in (logs, stored, response.text, str(response.headers)):
        assert KEY not in place
    assert QUESTION not in logs and QUESTION not in stored


# ------------------------------------------------------------------------------ other modes


def test_the_openrouter_settings_change_nothing_in_the_other_modes(
    endpoint, monkeypatch, db, redis_client
):
    monkeypatch.setenv("OPENROUTER_MODEL", "vendor/some-model:free")
    plain = create_app(settings=openrouter_settings(assistant_mode=""))
    assert plain.state.assistant_model is None and plain.state.assistant_classifier is None
    scripted = create_app(settings=openrouter_settings(assistant_mode="local-scripted"))
    assert isinstance(scripted.state.assistant_model, LocalScriptedModel)
    with pytest.raises(ValueError, match="NVIDIA_API_KEY"):
        create_app(settings=openrouter_settings(assistant_mode="nvidia"))
    assert endpoint.requests == []
