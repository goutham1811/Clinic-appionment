# ruff: noqa: F811  (the imported fixtures are used by name as test arguments)
"""The MSG91 adapter behind ``SmsProvider`` and the DLT template catalog (issue #54; SMS-06).

HTTP is faked with ``httpx.MockTransport``: no network, no real keys. Every value below is an
obvious fake. Fake-provider tests are unchanged; SMS-01 to SMS-05 run in test_sms_reminders.
"""

import json
import logging

import httpx
import pytest

from app.config import Settings
from app.notifications.msg91 import Msg91SmsProvider, SmsDeliveryError, SmsRefused
from app.notifications.sms import FakeSmsProvider, get_sms_provider
from app.notifications.templates import CATALOG, TemplatedText, render
from tests.test_bookings import TOMORROW, alice, clinic, ist, make_patient  # noqa: F401  (fixtures)
from tests.test_reschedule_cancel import book
from tests.test_sms_reminders import consent

PHONE = "+910000000001"
AUTH_KEY = "fake-auth-key-0000"
SENDER = "FAKEID"
TEMPLATE_IDS = {key: f"fake-template-{key}" for key in CATALOG}


def make_settings(**overrides) -> Settings:
    values = {
        "environment": "test",
        "sms_provider": "msg91",
        "msg91_auth_key": AUTH_KEY,
        "msg91_sender_id": SENDER,
        "msg91_template_ids": TEMPLATE_IDS,
    }
    values.update(overrides)
    return Settings(**values)


class Recorder:
    def __init__(self, status=200, body=None):
        self.requests: list[httpx.Request] = []
        self.status = status
        self.body = body if body is not None else {"type": "success", "message": "fake-req-1"}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, json=self.body)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


def provider(recorder: Recorder, **overrides) -> Msg91SmsProvider:
    return get_sms_provider(make_settings(**overrides), http_client=recorder.client())


# --- the catalog -----------------------------------------------------------------------------


# The exact text each caller built itself before the catalog existed (variables are fakes).
TODAYS_TEXT = {
    "login_otp": (
        {"code": "123456", "minutes": 5},
        "Your clinic verification code is 123456. It expires in 5 minutes.",
    ),
    "staff_readback_otp": (
        {"code": "123456", "minutes": 5},
        "Your clinic verification code is 123456. Read it to the front desk. "
        "It expires in 5 minutes.",
    ),
    "booking_confirmation": (
        {"doctor": "Dr Fake", "when": "Tuesday 3 March 2026, 10:00"},
        "Your appointment with Dr Fake is confirmed for Tuesday 3 March 2026, 10:00.",
    ),
    "reminder_24h": (
        {"doctor": "Dr Fake", "when": "Tuesday 3 March 2026, 10:00"},
        "Reminder: your appointment with Dr Fake is on Tuesday 3 March 2026, 10:00.",
    ),
    "handoff_nudge": (
        {"link": "http://localhost:5173/"},
        "You have a reply from the clinic. Open the chat to see it: http://localhost:5173/",
    ),
    "urgent_alert": (
        {"branch": "Fake Branch"},
        "Urgent: a patient message at Fake Branch needs staff attention now. Open the staff inbox.",
    ),
    "staff_cancelled": (
        {"doctor": "Dr Fake", "when": "Tuesday 3 March 2026, 10:00"},
        "Your appointment with Dr Fake on Tuesday 3 March 2026, 10:00 was cancelled by the "
        "clinic. Please contact the clinic or use the chat to book another time.",
    ),
    "staff_moved": (
        {"doctor": "Dr Fake", "when": "Tuesday 3 March 2026, 10:00"},
        "The clinic moved your appointment. It is now with Dr Fake on Tuesday 3 March 2026, 10:00.",
    ),
    "waitlist_offer": (
        {"doctor": "Dr Fake", "branch": "Fake Branch", "when": "Tuesday 3 March 2026, 10:00"},
        "A time has opened with Dr Fake at Fake Branch on Tuesday 3 March 2026, 10:00. "
        "Open the chat to book it before someone else does.",
    ),
}


def test_every_catalog_key_has_its_previous_text_pinned():
    assert set(TODAYS_TEXT) == set(CATALOG)


@pytest.mark.parametrize("key", sorted(CATALOG))
def test_catalog_text_is_identical_to_todays_text(key):
    variables, expected = TODAYS_TEXT[key]
    text = render(key, **variables)
    assert text == expected
    assert isinstance(text, str)
    assert text.template_key == key
    assert text.variables == {name: str(value) for name, value in variables.items()}


def test_catalog_covers_the_message_kinds():
    assert set(CATALOG) == {
        "login_otp",
        "staff_readback_otp",
        "booking_confirmation",
        "reminder_24h",
        "handoff_nudge",
        "urgent_alert",
        "staff_cancelled",
        "staff_moved",
        "waitlist_offer",
    }


def test_rendering_with_missing_variables_fails():
    with pytest.raises(KeyError):
        render("login_otp", code="123456")


def test_a_plain_string_is_not_templated():
    assert not isinstance("Your clinic verification code is 1.", TemplatedText)


# --- the adapter -----------------------------------------------------------------------------


def test_settings_select_the_msg91_provider():
    assert isinstance(get_sms_provider(make_settings()), Msg91SmsProvider)


def test_sends_the_template_id_and_variables_without_guessing():
    recorder = Recorder()
    provider(recorder).send(PHONE, render("login_otp", code="123456", minutes=5))
    (request,) = recorder.requests
    assert request.method == "POST"
    assert request.headers["authkey"] == AUTH_KEY
    payload = json.loads(request.content)
    assert payload["template_id"] == TEMPLATE_IDS["login_otp"]
    assert payload["sender"] == SENDER
    (recipient,) = payload["recipients"]
    assert recipient["mobiles"] == "910000000001"  # country code, no plus
    assert recipient["code"] == "123456"
    assert recipient["minutes"] == "5"


def test_a_body_without_a_template_key_is_refused_and_nothing_is_sent():
    recorder = Recorder()
    with pytest.raises(SmsRefused) as caught:
        provider(recorder).send(PHONE, "Your clinic verification code is 123456.")
    assert recorder.requests == []
    assert "123456" not in str(caught.value)
    assert PHONE not in str(caught.value)


def test_a_provider_failure_raises_without_phone_text_or_key():
    recorder = Recorder(status=401, body={"type": "error", "message": "bad authkey " + AUTH_KEY})
    with pytest.raises(SmsDeliveryError) as caught:
        provider(recorder).send(PHONE, render("login_otp", code="123456", minutes=5))
    shown = repr(caught.value) + str(caught.value)
    for secret in (PHONE, "123456", AUTH_KEY, "verification"):
        assert secret not in shown


def test_a_msg91_error_body_with_http_200_is_a_failure():
    recorder = Recorder(body={"type": "error", "message": "template mismatch"})
    with pytest.raises(SmsDeliveryError):
        provider(recorder).send(PHONE, render("login_otp", code="123456", minutes=5))


def test_a_network_error_is_a_content_free_failure():
    def boom(request):
        raise httpx.ConnectError("connection refused for " + PHONE + " " + AUTH_KEY)

    adapter = get_sms_provider(
        make_settings(), http_client=httpx.Client(transport=httpx.MockTransport(boom))
    )
    with pytest.raises(SmsDeliveryError) as caught:
        adapter.send(PHONE, render("login_otp", code="123456", minutes=5))
    shown = repr(caught.value) + str(caught.value)
    assert PHONE not in shown and AUTH_KEY not in shown
    assert caught.value.__cause__ is None or PHONE not in str(caught.value.__cause__)


def test_logs_carry_outcome_and_opaque_id_only(caplog):
    caplog.set_level(logging.DEBUG)
    ok = Recorder()
    provider(ok).send(PHONE, render("login_otp", code="123456", minutes=5))
    bad = Recorder(status=500)
    with pytest.raises(SmsDeliveryError):
        provider(bad).send(PHONE, render("login_otp", code="123456", minutes=5))
    logged = "\n".join(r.getMessage() + repr(r.__dict__) for r in caplog.records)
    for secret in (PHONE, "910000000001", "123456", AUTH_KEY, "verification", "expires"):
        assert secret not in logged
    assert "fake-req-1" in logged or "login_otp" in logged


def test_settings_do_not_show_the_auth_key():
    assert AUTH_KEY not in repr(make_settings())
    assert AUTH_KEY not in str(make_settings())


@pytest.mark.parametrize(
    "missing",
    [
        {"msg91_auth_key": None},
        {"msg91_sender_id": None},
        {"msg91_template_ids": {}},
        {"msg91_template_ids": {"login_otp": "x"}},  # a kind with no template id
    ],
)
def test_msg91_needs_its_credentials_and_every_template(missing):
    with pytest.raises(ValueError) as caught:
        make_settings(**missing)
    assert AUTH_KEY not in str(caught.value)


def test_a_template_variable_cannot_override_the_recipient():
    recorder = Recorder()
    provider(recorder).send(PHONE, render("login_otp", code="1", minutes=5, mobiles="919999999999"))
    (recipient,) = json.loads(recorder.requests[0].content)["recipients"]
    assert recipient["mobiles"] == "910000000001"


# --- SMS-06: the notification service works unchanged behind the interface -------------------


@pytest.fixture
def sms_recorder():
    return Recorder()


@pytest.fixture
def sms(sms_recorder):
    return provider(sms_recorder)


def test_sms_06_confirmation_goes_through_the_real_adapter_unchanged(
    client, clinic, alice, sms, sms_recorder
):
    assert consent(alice).status_code == 200
    book(alice, clinic, 10)
    confirmations = [
        json.loads(r.content)
        for r in sms_recorder.requests
        if json.loads(r.content)["template_id"] == TEMPLATE_IDS["booking_confirmation"]
    ]
    (payload,) = confirmations
    assert "Tuesday 3 March 2026" in payload["recipients"][0]["when"]


def test_sms_06_the_fake_provider_still_takes_templated_text():
    fake = FakeSmsProvider()
    fake.send(PHONE, render("handoff_nudge", link="http://localhost:5173/"))
    assert fake.sent[0].body == (
        "You have a reply from the clinic. Open the chat to see it: http://localhost:5173/"
    )


def test_a_waitlist_offer_goes_through_the_real_adapter_as_a_template(
    client, clinic, alice, sms, sms_recorder
):
    from app.waitlist import offer_freed_time
    from tests.test_waitlist import freed_at, join

    assert consent(alice).status_code == 200
    join(alice, clinic)
    assert offer_freed_time(clinic.db, sms, freed_at(clinic, 10), ist(TOMORROW, 0)) is True
    (request,) = sms_recorder.requests
    payload = json.loads(request.content)
    assert payload["template_id"] == TEMPLATE_IDS["waitlist_offer"]
    assert set(payload["recipients"][0]) == {"mobiles", "doctor", "branch", "when"}
