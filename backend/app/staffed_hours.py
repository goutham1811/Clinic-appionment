"""Staffed hours of a branch's handoff inbox (plan section 8.6, D4, D38).

``branches.staffed_hours`` is JSON such as ``{"days": "daily", "from": "08:00", "to": "20:00"}``.
``days`` is ``"daily"`` or a list of ``mon`` to ``sun``. A window whose ``to`` is not after its
``from`` runs past midnight and belongs to the day it starts on. ``"24:00"`` means the end of
the day. Times are in the branch's timezone.

Hours that are missing or unreadable mean the desk is never staffed: nothing is promised.
"""

from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MINUTES_PER_DAY = 24 * 60
SEARCH_DAYS = 8  # any weekly pattern opens again within a week


def _minutes(value: str) -> int:
    hours, minutes = value.split(":")
    h, m = int(hours), int(minutes)
    if not (0 <= h <= 24 and 0 <= m < 60) or (h == 24 and m != 0):
        raise ValueError(value)
    return h * 60 + m


def _parse(hours: dict[str, Any]) -> tuple[frozenset[int], int, int] | None:
    """The weekdays (0 = Monday), the opening minute and the length in minutes."""
    try:
        days = hours["days"]
        weekdays = (
            frozenset(range(7))
            if days == "daily"
            else frozenset(WEEKDAYS.index(str(day).lower()) for day in days)
        )
        opens = _minutes(hours["from"])
        length = (_minutes(hours["to"]) - opens) % MINUTES_PER_DAY or MINUTES_PER_DAY
    except (KeyError, TypeError, ValueError):
        return None
    return weekdays, opens, length


def _window(
    parsed: tuple[frozenset[int], int, int], tz: ZoneInfo, day: date
) -> tuple[datetime, datetime] | None:
    weekdays, opens, length = parsed
    if day.weekday() not in weekdays:
        return None
    start = datetime.combine(day, time(), tzinfo=tz) + timedelta(minutes=opens)
    start_utc = start.astimezone(UTC)
    return start_utc, start_utc + timedelta(minutes=length)


def desk_is_staffed(hours: dict[str, Any], timezone: str, now: datetime) -> bool:
    parsed = _parse(hours)
    if parsed is None:
        return False
    tz = ZoneInfo(timezone)
    today = now.astimezone(tz).date()
    for day in (today - timedelta(days=1), today):  # yesterday's window may run past midnight
        window = _window(parsed, tz, day)
        if window and window[0] <= now < window[1]:
            return True
    return False


def next_desk_opening(hours: dict[str, Any], timezone: str, now: datetime) -> datetime | None:
    """The next moment a window opens after ``now`` (UTC), or None when there are no hours."""
    parsed = _parse(hours)
    if parsed is None:
        return None
    tz = ZoneInfo(timezone)
    today = now.astimezone(tz).date()
    for offset in range(SEARCH_DAYS):
        window = _window(parsed, tz, today + timedelta(days=offset))
        if window and window[0] > now:
            return window[0]
    return None
