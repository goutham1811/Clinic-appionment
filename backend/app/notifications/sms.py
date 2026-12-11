"""SMS goes through a provider interface so the real provider (DLT-registered) can be swapped in.

Tests use ``FakeSmsProvider``, which captures every message so they can read an OTP and check
what was and was not sent. Never put real phone numbers or provider credentials in the repo.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

import httpx

from app.clock import Clock, SystemClock
from app.config import Settings


@dataclass(frozen=True)
class SentSms:
    to: str
    body: str
    sent_at: datetime


class SmsProvider(Protocol):
    def send(self, to: str, body: str) -> None: ...


class FakeSmsProvider:
    def __init__(self, clock: Clock | None = None):
        self._clock = clock or SystemClock()
        self.sent: list[SentSms] = []

    def send(self, to: str, body: str) -> None:
        self.sent.append(SentSms(to=to, body=body, sent_at=self._clock.now()))

    def last_to(self, phone: str) -> SentSms | None:
        for message in reversed(self.sent):
            if message.to == phone:
                return message
        return None

    def clear(self) -> None:
        self.sent.clear()


def get_sms_provider(
    settings: Settings, clock: Clock | None = None, http_client: httpx.Client | None = None
) -> SmsProvider:
    if settings.sms_provider == "fake":
        return FakeSmsProvider(clock)
    if settings.sms_provider == "msg91":
        from app.notifications.msg91 import Msg91SmsProvider

        return Msg91SmsProvider(settings, http_client)
    raise ValueError(f"unknown SMS provider: {settings.sms_provider!r}")
