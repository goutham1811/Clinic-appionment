"""The real model in the running backend (issue #211): ``ASSISTANT_MODE=nvidia``.

Every test replaces httpx's network transport with a fake one, so nothing leaves the process and
the key is an invented one. The app is built the way the server builds it.
"""

import json
import logging
import socket
import threading

import httpx
import pytest
from assistant.model import ModelCallFailed
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text

from app import nvidia_assistant
from app.auth.sessions import create_session
from app.clock import FakeClock
from app.config import Settings
from app.local_assistant import LocalScriptedModel
from app.main import app_factory, create_app
from app.notifications.sms import FakeSmsProvider
from tests.conftest import START_OF_TEST_TIME, TEST_DATABASE_URL, TEST_REDIS_URL
from tests.factories import make_account, make_branch

KEY = "nvapi-test-not-a-real-key-0123456789"
PHONE = "+910000007822"
QUESTION = "synthetic question about parking zebra"
UNAVAILABLE = "The assistant is not available right now"


def nvidia_settings(**overrides) -> Settings:
    values = {
        "environment": "local",
        "database_url": TEST_DATABASE_URL,
        "redis_url": TEST_REDIS_URL,
        "assistant_mode": "nvidia",
        **overrides,
    }
    return Settings(**values)


def completion(content=None, tool=None, finish=None) -> httpx.Response:
    message = {"role": "assistant", "content": content}
    if tool:
        name, args = tool
        function = {"name": name, "arguments": json.dumps(args)}
        message["tool_calls"] = [{"id": "call-1", "type": "function", "function": function}]
    reason = finish or ("tool_calls" if tool else "stop")
    return httpx.Response(
        200,
        json={
            "id": "c",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [{"index": 0, "message": message, "finish_reason": reason}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
        },
    )


class FakeEndpoint:
    """Stands in for the network. ``classify`` and ``chat`` each return a response or raise."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.classify = lambda: completion(tool=("report_urgency", {"urgent": False}))
        self.chat = lambda: completion("Synthetic model answer.")

    def handle(self, request: httpx.Request) -> httpx.Response:
        request.read()
        self.requests.append(request)
        response = (self.classify if self.is_classifier(request) else self.chat)()
        response.request = request
        return response

    @staticmethod
    def is_classifier(request) -> bool:
        tools = json.loads(request.content).get("tools") or []
        return [t["function"]["name"] for t in tools] == ["report_urgency"]


@pytest.fixture(autouse=True)
def no_real_network(monkeypatch):
    """A second lock: if a client ever got round the fake transport, no outside name resolves."""
    resolve = socket.getaddrinfo

    def local_only(host, *args, **kwargs):
        if host not in ("localhost", "127.0.0.1", "db", "redis", None):
            raise AssertionError(f"a test tried to reach {host}")
        return resolve(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", local_only)


@pytest.fixture
def endpoint(monkeypatch) -> FakeEndpoint:
    fake = FakeEndpoint()
    monkeypatch.setattr(
        httpx.HTTPTransport, "handle_request", lambda _, request: fake.handle(request)
    )
    monkeypatch.setenv("NVIDIA_API_KEY", KEY)
    return fake


@pytest.fixture
def clinic(db):
    with db.begin() as conn:
        branch = make_branch(conn)
        account_id, _ = make_account(conn, PHONE)
    return branch, account_id


@pytest.fixture
def chat(endpoint, clinic, redis_client):
    clock = FakeClock(START_OF_TEST_TIME)
    app = create_app(settings=nvidia_settings(), clock=clock, sms=FakeSmsProvider(clock))

    def ask(client, message=QUESTION, signed_in=False):
        headers = {}
        if signed_in:
            with app.state.engine.begin() as conn:
                token, _, _ = create_session(conn, clinic[1], clock.now())
            headers["Authorization"] = f"Bearer {token}"
        return client.post(
            "/assistant/turn", json={"message": message, "branch_id": clinic[0]}, headers=headers
        )

    with TestClient(app) as client:
        yield lambda *args, **kwargs: ask(client, *args, **kwargs)
    # As in test_local_assistant: let a queued outage close land before the tables are truncated.
    app.state.prescreen_storage._primary.flush()


def events(response) -> list[dict]:
    return [json.loads(line) for line in response.text.splitlines() if line]


def said(response) -> str:
    return " ".join(e["delta"] for e in events(response) if e["type"] == "text")


# ------------------------------------------------------------------------------ starting up


@pytest.mark.parametrize("value", [None, "", "   "])
def test_it_refuses_to_start_without_a_key_and_says_what_to_set(monkeypatch, value):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    if value is not None:
        monkeypatch.setenv("NVIDIA_API_KEY", value)
    monkeypatch.setenv("ASSISTANT_MODE", "nvidia")
    with pytest.raises(ValueError, match="NVIDIA_API_KEY"):
        app_factory()


@pytest.mark.parametrize("environment", ["test", "staging", "production"])
def test_it_is_refused_outside_local_even_with_a_key(endpoint, environment):
    hosted = {  # everything else a hosted environment asks for, so only the mode is wrong
        "database_sslmode": "verify-full",
        "redis_url": "rediss://redis.invalid:6379/0",
        "slot_token_secret": "s" * 40,
        "auth_secret": "a" * 40,
        "mfa_encryption_key": "m" * 40,
    }
    assert nvidia_settings(environment=environment, assistant_mode="", **hosted)
    with pytest.raises(ValidationError, match="ENVIRONMENT=local only") as err:
        nvidia_settings(environment=environment, **hosted)
    assert KEY not in str(err.value)


def test_settings_load_without_a_key_for_the_processes_that_use_no_model(monkeypatch):
    """The worker, migrations, seeding and break-glass recovery read Settings, not the model."""
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "local")
    monkeypatch.setenv("ASSISTANT_MODE", "nvidia")
    assert Settings().assistant_mode == "nvidia"


@pytest.mark.parametrize("bad", ["secretpart one", "secretpart" * 40, "secretpart\u2019"])
def test_an_unusable_key_is_refused_without_showing_it(monkeypatch, bad):
    monkeypatch.setenv("NVIDIA_API_KEY", bad)
    with pytest.raises(ValueError, match="NVIDIA_API_KEY") as err:
        create_app(settings=nvidia_settings())
    assert "secretpart" not in str(err.value)


def test_the_key_file_is_never_used(monkeypatch, tmp_path):
    from assistant import nvidia

    key_file = tmp_path / "key"
    key_file.write_text(KEY)
    key_file.chmod(0o600)
    monkeypatch.setattr(nvidia, "NVIDIA_KEY_FILE", key_file)
    monkeypatch.setattr(nvidia.load_nvidia_key, "__defaults__", (None, key_file))
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    with pytest.raises(ValueError, match="NVIDIA_API_KEY"):
        create_app(settings=nvidia_settings())


def test_a_key_put_in_the_env_file_is_not_used(monkeypatch, tmp_path):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(f"ASSISTANT_MODE=nvidia\nNVIDIA_API_KEY={KEY}\n")
    settings = Settings(_env_file=env_file)
    assert settings.assistant_mode == "nvidia"
    with pytest.raises(ValueError, match="NVIDIA_API_KEY") as err:
        create_app(settings=settings)
    assert KEY not in str(err.value)


# Few and short values: pydantic shortens a long input, which would hide a leak here.
@pytest.mark.parametrize(
    "lines",
    [
        f"ENVIRONMENT=test\nASSISTANT_MODE=nvidia\nNVIDIA_API_KEY={KEY}\n",
        f"ENVIRONMENT=production\nNVIDIA_API_KEY={KEY}\n",
        f"ASSISTANT_MODE={KEY}\n",
        f"ENVIRONMENT={KEY}\nASSISTANT_MODE=nvidia\n",
    ],
    ids=["mode refused", "hosted check", "key as the mode", "key as the environment"],
)
def test_a_settings_error_never_shows_a_key_from_the_env_file(monkeypatch, tmp_path, lines):
    for name in ("ENVIRONMENT", "ASSISTANT_MODE", "NVIDIA_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(lines)
    with pytest.raises(ValidationError) as err:
        Settings(_env_file=env_file)
    assert KEY not in str(err.value) and KEY[-12:] not in str(err.value)


def test_the_settings_never_hold_the_key(endpoint):
    settings = nvidia_settings()
    assert KEY not in repr(settings) and KEY not in settings.model_dump_json()


# ------------------------------------------------------------------------------ answering


def test_a_question_is_screened_and_answered_by_the_model(chat, endpoint):
    from assistant.nvidia import DEFAULT_NVIDIA_MODEL

    response = chat()
    assert response.status_code == 200
    assert "Synthetic model answer." in said(response)
    assert not any(e["type"] == "emergency" for e in events(response))
    assert [endpoint.is_classifier(r) for r in endpoint.requests] == [True, False]
    for request in endpoint.requests:
        assert request.url.host == "integrate.api.nvidia.com"
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert json.loads(request.content)["model"] == DEFAULT_NVIDIA_MODEL


def test_the_classifier_can_start_the_urgent_flow(chat, endpoint):
    endpoint.classify = lambda: completion(tool=("report_urgency", {"urgent": True}))
    response = chat()
    assert any(e["type"] == "emergency" for e in events(response))
    assert all(endpoint.is_classifier(r) for r in endpoint.requests)  # the chat model never ran


def raises(exc):
    def step():
        raise exc

    return step


FAILURES = {  # the text of each one holds the key and the message, so a leak would show
    "timeout": raises(httpx.ReadTimeout(f"{KEY} {QUESTION}")),
    "connection": raises(httpx.ConnectError(f"{KEY} {QUESTION}")),
    "http 500": lambda: httpx.Response(500, json={"error": {"message": f"{KEY} {QUESTION}"}}),
    "http 401": lambda: httpx.Response(401, json={"error": {"message": f"{KEY} {QUESTION}"}}),
    "http 402": lambda: httpx.Response(402, json={"error": {"message": "credits"}}),
    "http 404": lambda: httpx.Response(404, json={"error": {"message": f"{KEY} {QUESTION}"}}),
    "http 429": lambda: httpx.Response(429, json={"error": {"message": f"{KEY} {QUESTION}"}}),
    "http 429 daily": lambda: httpx.Response(429, json={"error": {"message": "per day"}}),
    "not json": lambda: httpx.Response(
        200, content=b"{broken", headers={"content-type": "application/json"}
    ),
    "wrong shape": lambda: httpx.Response(200, json={"choices": "none"}),
    # The output limit ran out inside the model's own thinking: no text and no tool call.
    "cut off, no text": lambda: completion(content=None, finish="length"),
}


@pytest.mark.parametrize("failure", FAILURES.values(), ids=FAILURES.keys())
def test_a_model_failure_gives_the_safe_fallback(chat, endpoint, failure):
    endpoint.chat = failure
    response = chat()
    assert response.status_code == 200
    assert UNAVAILABLE in said(response)


@pytest.mark.parametrize("failure", FAILURES.values(), ids=FAILURES.keys())
def test_a_classifier_failure_shows_guidance_and_the_chat_goes_on(chat, endpoint, failure):
    endpoint.classify = failure
    response = chat()
    assert response.status_code == 200
    assert any(e["type"] == "emergency" for e in events(response))
    assert "Synthetic model answer." in said(response)


def test_the_breaker_stops_asking_a_failing_classifier(chat, endpoint):
    endpoint.classify = FAILURES["timeout"]
    for _ in range(5):
        chat()
    assert sum(endpoint.is_classifier(r) for r in endpoint.requests) == 3


def request_for(message="hi"):
    from assistant.model import ModelRequest

    return ModelRequest("orchestrator", "system", [], [{"role": "user", "content": message}])


def test_two_patients_can_be_answered_at_the_same_time(endpoint):
    both_in_flight = threading.Barrier(2, timeout=10)

    def answer():
        both_in_flight.wait()
        return completion("ok")

    endpoint.chat = answer
    model, _ = nvidia_assistant.build(KEY)
    replies, errors = [], []

    def ask():
        try:
            replies.append(model.create(request_for()).text)
        except Exception as exc:  # noqa: BLE001  (reported by the assertion below)
            errors.append(exc)

    threads = [threading.Thread(target=ask) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert (replies, errors) == (["ok", "ok"], [])


# ------------------------------------------------------------- why a call failed (issue #213)


LOGGED_AS = {
    "timeout": "timeout",
    "connection": "connection_error",
    "http 401": "http_401",
    "http 402": "http_402",
    "http 404": "http_404",
    "http 429": "http_429",
    "http 429 daily": "http_429",
    "http 500": "http_500",
    "not json": "JSONDecodeError",
    "cut off, no text": "ModelCallFailed",
}


def failure_lines(caplog) -> list[str]:
    found = [r for r in caplog.records if r.name == "app.nvidia_assistant"]
    assert all(r.levelno == logging.WARNING and not r.exc_info for r in found)
    return [r.getMessage() for r in found]


@pytest.mark.parametrize("failing", LOGGED_AS)
@pytest.mark.parametrize("caller", ["orchestrator", "classifier"])
def test_a_failed_call_logs_one_line_with_caller_type_and_seconds(
    endpoint, caplog, monkeypatch, caller, failing
):
    endpoint.chat = endpoint.classify = FAILURES[failing]
    ticks = iter([100.0, 102.34])
    monkeypatch.setattr(nvidia_assistant, "perf_counter", lambda: next(ticks))
    model, classifier = nvidia_assistant.build(KEY)
    with pytest.raises(ModelCallFailed):
        if caller == "classifier":
            classifier.is_urgent(QUESTION)
        else:
            model.create(request_for(QUESTION))
    assert failure_lines(caplog) == [
        f"model_call_failed caller={caller} failure={LOGGED_AS[failing]} elapsed_s=2.3"
    ]


def test_a_turn_logs_each_failed_call_once(chat, endpoint, caplog):
    endpoint.classify = FAILURES["timeout"]
    endpoint.chat = FAILURES["http 401"]
    assert UNAVAILABLE in said(chat())
    lines = [line.rsplit(" ", 1)[0] for line in failure_lines(caplog)]
    assert lines == [
        "model_call_failed caller=classifier failure=timeout",
        "model_call_failed caller=orchestrator failure=http_401",
    ]


def test_a_reply_cut_off_after_some_text_is_still_answered(endpoint):
    endpoint.chat = lambda: completion("The clinic is open from", finish="length")
    model, _ = nvidia_assistant.build(KEY)
    assert model.create(request_for()).text == "The clinic is open from"


def test_a_call_that_works_logs_no_failure(chat, endpoint, caplog):
    chat()
    assert failure_lines(caplog) == []


# ------------------------------------------------------------------------------ privacy


def database_dump(engine) -> str:
    with engine.connect() as conn:
        tables = conn.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ).scalars()
        return "\n".join(
            str(conn.execute(text(f'SELECT t::text FROM "{table}" t')).scalars().all())
            for table in tables
        )


@pytest.mark.parametrize("failing", [None, *FAILURES])
def test_the_key_and_the_message_reach_no_log_response_or_table(
    chat, endpoint, db, caplog, capfd, failing
):
    caplog.set_level(logging.DEBUG)  # the worst case: a debug root logger
    if failing:
        endpoint.chat = endpoint.classify = FAILURES[failing]
    response = chat(signed_in=True)
    assert response.status_code == 200
    assert endpoint.requests
    assert bool(failure_lines(caplog)) == bool(failing)
    printed = "".join(capfd.readouterr())
    logs = caplog.text + "".join(str(r.__dict__) for r in caplog.records) + printed
    stored = database_dump(db)
    for place in (logs, stored, response.text, str(response.headers)):
        assert KEY not in place
    assert QUESTION not in logs and QUESTION not in stored
    assert PHONE not in logs  # the accounts table holds the phone, by design


def test_the_built_objects_do_not_show_the_key(endpoint):
    model, classifier = nvidia_assistant.build(KEY)
    assert KEY not in repr(model) + repr(classifier) + repr(vars(model))


# ------------------------------------------------------------------------------ other modes


def test_an_explicit_model_is_never_replaced(endpoint, db, redis_client):
    sentinel = object()
    app = create_app(settings=nvidia_settings(), assistant_model=sentinel)
    assert app.state.assistant_model is sentinel


def test_a_key_in_the_shell_changes_nothing_in_the_other_modes(endpoint, db, redis_client):
    plain = create_app(settings=nvidia_settings(assistant_mode=""))
    assert plain.state.assistant_model is None and plain.state.assistant_classifier is None
    scripted = create_app(settings=nvidia_settings(assistant_mode="local-scripted"))
    assert isinstance(scripted.state.assistant_model, LocalScriptedModel)
    assert endpoint.requests == []
