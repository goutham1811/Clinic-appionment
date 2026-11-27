"""Email goes through a provider interface, like SMS. Used for the dormant-number notice (D23).

Tests use ``FakeEmailProvider``. No real addresses or provider credentials in the repo.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.clock import Clock, SystemClock
from app.config import Settings


@dataclass(frozen=True)
class SentEmail:
    to: str
    subject: str
    body: str
    sent_at: datetime


class EmailProvider(Protocol):
    def send(self, to: str, subject: str, body: str) -> None: ...


class FakeEmailProvider:
    def __init__(self, clock: Clock | None = None):
        self._clock = clock or SystemClock()
        self.sent: list[SentEmail] = []

    def send(self, to: str, subject: str, body: str) -> None:
        self.sent.append(SentEmail(to=to, subject=subject, body=body, sent_at=self._clock.now()))


def get_email_provider(settings: Settings, clock: Clock | None = None) -> EmailProvider:
    if settings.email_provider == "fake":
        return FakeEmailProvider(clock)
    raise ValueError(f"unknown email provider: {settings.email_provider!r}")
