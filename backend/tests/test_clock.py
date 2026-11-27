from datetime import UTC, datetime, timedelta

import pytest

from app.clock import FakeClock, SystemClock


def test_fake_clock_only_moves_when_told(clock):
    first = clock.now()
    assert clock.now() == first
    clock.advance(minutes=5)
    assert clock.now() == first + timedelta(minutes=5)


def test_fake_clock_can_be_set_and_is_always_utc():
    clock = FakeClock(datetime(2026, 1, 1, tzinfo=UTC))
    clock.set(datetime(2026, 6, 1, 12, 0, tzinfo=UTC))
    assert clock.now() == datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    assert clock.now().utcoffset() == timedelta(0)


def test_fake_clock_rejects_naive_datetimes():
    with pytest.raises(ValueError):
        FakeClock(datetime(2026, 1, 1))


def test_system_clock_returns_aware_utc():
    assert SystemClock().now().utcoffset() == timedelta(0)
