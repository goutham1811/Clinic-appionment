"""The clock every part of the backend reads time from.

Production code asks a ``Clock`` for the time and never calls ``datetime.now()`` itself, so
tests can move time forward (hold expiry, OTP windows, session timeouts, retention jobs)
without waiting. All times are timezone-aware UTC.
"""

from datetime import UTC, datetime, timedelta
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime: ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class FakeClock:
    """A clock that only moves when the test says so."""

    def __init__(self, start: datetime):
        self._now = self._check(start)

    @staticmethod
    def _check(value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("FakeClock needs a timezone-aware datetime")
        return value.astimezone(UTC)

    def now(self) -> datetime:
        return self._now

    def set(self, value: datetime) -> None:
        self._now = self._check(value)

    def advance(self, **kwargs: float) -> None:
        """Move forward, for example ``clock.advance(minutes=5)`` or ``clock.advance(days=1)``."""
        self._now += timedelta(**kwargs)
