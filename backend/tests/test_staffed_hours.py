"""Staffed hours (plan section 8.6, D4, D38): is the desk open, and when does it next open?

Unit tests, no database. Branch time is IST (UTC+5:30). 2026-03-02 is a Monday.
"""

from datetime import UTC, datetime

import pytest

from app.staffed_hours import desk_is_staffed, next_desk_opening

TZ = "Asia/Kolkata"
DAILY = {"days": "daily", "from": "08:00", "to": "20:00"}


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=UTC)


def test_staffed_inside_the_window_and_not_outside():
    assert desk_is_staffed(DAILY, TZ, utc(2026, 3, 2, 3, 30))  # 09:00 IST
    assert not desk_is_staffed(DAILY, TZ, utc(2026, 3, 2, 16, 30))  # 22:00 IST
    assert not desk_is_staffed(DAILY, TZ, utc(2026, 3, 2, 2, 0))  # 07:30 IST


def test_the_window_opens_at_the_start_and_closes_at_the_end():
    assert desk_is_staffed(DAILY, TZ, utc(2026, 3, 2, 2, 30))  # 08:00 IST sharp
    assert not desk_is_staffed(DAILY, TZ, utc(2026, 3, 2, 14, 30))  # 20:00 IST sharp


def test_next_opening_tonight_is_tomorrow_morning():
    assert next_desk_opening(DAILY, TZ, utc(2026, 3, 2, 16, 30)) == utc(2026, 3, 3, 2, 30)


def test_next_opening_before_opening_is_the_same_day():
    assert next_desk_opening(DAILY, TZ, utc(2026, 3, 2, 22, 0)) == utc(2026, 3, 3, 2, 30)
    assert next_desk_opening(DAILY, TZ, utc(2026, 3, 2, 1, 0)) == utc(2026, 3, 2, 2, 30)


def test_next_opening_while_staffed_is_the_next_window_not_now():
    assert next_desk_opening(DAILY, TZ, utc(2026, 3, 2, 3, 30)) == utc(2026, 3, 3, 2, 30)


def test_listed_days_only():
    weekdays = {"days": ["mon", "tue", "wed", "thu", "fri"], "from": "08:00", "to": "20:00"}
    saturday_morning = utc(2026, 3, 7, 4, 0)  # 09:30 IST on a Saturday
    assert not desk_is_staffed(weekdays, TZ, saturday_morning)
    assert next_desk_opening(weekdays, TZ, saturday_morning) == utc(2026, 3, 9, 2, 30)  # Monday


def test_a_window_that_crosses_midnight():
    overnight = {"days": "daily", "from": "22:00", "to": "06:00"}
    assert desk_is_staffed(overnight, TZ, utc(2026, 3, 2, 16, 30))  # 22:00 IST Monday
    assert desk_is_staffed(overnight, TZ, utc(2026, 3, 2, 21, 30))  # 03:00 IST Tuesday
    assert not desk_is_staffed(overnight, TZ, utc(2026, 3, 3, 3, 0))  # 08:30 IST Tuesday
    assert next_desk_opening(overnight, TZ, utc(2026, 3, 3, 3, 0)) == utc(2026, 3, 3, 16, 30)


def test_a_cross_midnight_window_belongs_to_the_day_it_starts_on():
    friday_night = {"days": ["fri"], "from": "22:00", "to": "06:00"}
    assert desk_is_staffed(friday_night, TZ, utc(2026, 3, 6, 21, 30))  # 03:00 IST Saturday
    assert not desk_is_staffed(friday_night, TZ, utc(2026, 3, 7, 21, 30))  # Sunday 03:00 IST


def test_twenty_four_hours():
    always = {"days": "daily", "from": "00:00", "to": "24:00"}
    assert desk_is_staffed(always, TZ, utc(2026, 3, 2, 18, 0))


def test_no_staffed_hours_configured_means_the_desk_is_not_staffed():
    assert not desk_is_staffed({}, TZ, utc(2026, 3, 2, 3, 30))
    assert next_desk_opening({}, TZ, utc(2026, 3, 2, 3, 30)) is None


@pytest.mark.parametrize(
    "bad",
    ["08:99", "08:60", "25:00", "24:30", "-1:00", "8", "08:00:00", "ab:cd", ""],
)
def test_malformed_times_mean_the_desk_is_never_staffed(bad):
    hours = {"days": "daily", "from": bad, "to": "20:00"}
    assert not desk_is_staffed(hours, TZ, utc(2026, 3, 2, 5, 0))
    assert next_desk_opening(hours, TZ, utc(2026, 3, 2, 5, 0)) is None


def test_the_end_of_the_day_is_written_24_00_only():
    hours = {"days": "daily", "from": "08:00", "to": "24:00"}
    assert desk_is_staffed(hours, TZ, utc(2026, 3, 2, 12, 0))
