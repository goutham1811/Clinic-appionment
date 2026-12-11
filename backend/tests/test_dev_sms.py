"""The dev-only OTP reader (issue #125): ``POST /__dev/last-sms`` exists only on a local server
with the fake SMS provider, and is not registered anywhere else."""

import pytest
from fastapi.testclient import TestClient

from app.clock import FakeClock
from app.config import Settings
from app.main import create_app
from app.notifications.sms import FakeSmsProvider
from tests.conftest import START_OF_TEST_TIME, TEST_DATABASE_URL, TEST_REDIS_URL

PHONE = "+910000007801"
PATH = "/__dev/last-sms"
SECRET = "a-long-random-secret-for-tests-only-0123456789"


def settings_for(environment: str, sms_provider: str) -> Settings:
    extra: dict = {}
    if environment in ("staging", "production"):
        extra = dict(
            database_sslmode="verify-full",
            slot_token_secret=SECRET,
            auth_secret="x" * 32,
            mfa_encryption_key="m" * 32,
        )
    redis_url = TEST_REDIS_URL
    if environment in ("staging", "production"):
        redis_url = "rediss://cache.example.invalid:6380/0"
    if sms_provider == "msg91":
        from app.notifications.templates import CATALOG

        extra.update(
            msg91_auth_key="not-a-real-key",
            msg91_sender_id="DEMOID",
            msg91_template_ids={key: f"tpl-{key}" for key in CATALOG},
        )
    return Settings(
        environment=environment,
        sms_provider=sms_provider,
        database_url=TEST_DATABASE_URL,
        redis_url=redis_url,
        **extra,
    )


def build(environment: str, sms_provider: str):
    settings = settings_for(environment, sms_provider)
    clock = FakeClock(START_OF_TEST_TIME)
    sms = FakeSmsProvider(clock) if sms_provider == "fake" else None
    return create_app(settings=settings, clock=clock, sms=sms)


@pytest.mark.parametrize("sms_provider", ["fake", "msg91"])
@pytest.mark.parametrize("environment", ["local", "test", "staging", "production"])
def test_the_route_exists_only_for_local_with_the_fake_provider(environment, sms_provider):
    app = build(environment, sms_provider)
    paths = {getattr(route, "path", None) for route in app.routes}
    expected = environment == "local" and sms_provider == "fake"
    assert (PATH in paths) is expected
    if not expected:
        # not registered at all: the request meets no handler
        assert TestClient(app).post(PATH, json={"to": PHONE}).status_code == 404


def test_it_returns_the_latest_message_and_its_code_for_a_phone():
    app = build("local", "fake")
    sms = app.state.sms
    sms.send(PHONE, "Your demo code is 111111. Do not share it.")
    sms.send("+910000007802", "Your demo code is 222222.")
    sms.send(PHONE, "Your demo code is 482913. Do not share it.")
    body = TestClient(app).post(PATH, json={"to": PHONE}).json()
    assert body["code"] == "482913"
    assert "482913" in body["body"]
    assert body["to"] == PHONE


def test_it_says_so_when_nothing_was_sent():
    app = build("local", "fake")
    response = TestClient(app).post(PATH, json={"to": PHONE})
    assert response.status_code == 200
    assert response.json()["body"] is None
    assert response.json()["code"] is None


def test_it_is_not_registered_when_a_non_fake_provider_object_is_passed():
    class Recorder:
        def send(self, to: str, body: str) -> None: ...

    app = create_app(
        settings=settings_for("local", "fake"),
        clock=FakeClock(START_OF_TEST_TIME),
        sms=Recorder(),
    )
    assert PATH not in {getattr(route, "path", None) for route in app.routes}


def test_reading_a_code_does_not_log_it(caplog):
    app = build("local", "fake")
    app.state.sms.send(PHONE, "Your demo code is 482913.")
    with caplog.at_level("DEBUG"):
        TestClient(app).post(PATH, json={"to": PHONE})
    assert "482913" not in caplog.text
    assert PHONE not in caplog.text
