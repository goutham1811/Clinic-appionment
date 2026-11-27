import pytest

from app.config import Settings
from app.notifications.sms import FakeSmsProvider, get_sms_provider

FAKE_PHONE = "+910000000001"
OTHER_FAKE_PHONE = "+910000000002"


def test_fake_provider_captures_every_message_in_order(sms):
    sms.send(FAKE_PHONE, "Your code is 123456")
    sms.send(OTHER_FAKE_PHONE, "Reminder")
    assert [m.to for m in sms.sent] == [FAKE_PHONE, OTHER_FAKE_PHONE]
    assert sms.last_to(FAKE_PHONE).body == "Your code is 123456"


def test_fake_provider_can_prove_nothing_was_sent(sms):
    assert sms.sent == []
    assert sms.last_to(FAKE_PHONE) is None


def test_fake_provider_stamps_messages_with_the_clock(clock):
    sms = FakeSmsProvider(clock=clock)
    clock.advance(minutes=3)
    sms.send(FAKE_PHONE, "hello")
    assert sms.sent[0].sent_at == clock.now()


def test_clear_resets_the_capture(sms):
    sms.send(FAKE_PHONE, "hello")
    sms.clear()
    assert sms.sent == []


def test_settings_select_the_fake_provider():
    provider = get_sms_provider(Settings(environment="test", sms_provider="fake"))
    assert isinstance(provider, FakeSmsProvider)


def test_unknown_provider_is_refused():
    with pytest.raises(ValueError):
        get_sms_provider(Settings(environment="test", sms_provider="carrier-pigeon"))
