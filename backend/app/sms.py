from __future__ import annotations

import logging
from typing import Protocol

from app.config import Settings

log = logging.getLogger("clinic.sms")


class SmsProvider(Protocol):
    def send(self, to: str, message: str) -> None: ...


class ConsoleSmsProvider:
    """Development only: prints the message instead of sending it."""

    def send(self, to: str, message: str) -> None:
        print(f"[DEV SMS] to {to}: {message}")


def build_sms_provider(settings: Settings) -> SmsProvider:
    if settings.sms_provider == "console":
        if settings.environment == "production":
            raise RuntimeError("The console SMS provider cannot be used in production")
        return ConsoleSmsProvider()
    raise NotImplementedError(
        "Configure a DLT-approved SMS provider (see issue #15) and add it behind SmsProvider"
    )
