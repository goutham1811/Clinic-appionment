"""Timestamps are stored in UTC and shown in the branch's timezone."""

from datetime import datetime
from zoneinfo import ZoneInfo


def to_branch_time(value: datetime, branch_timezone: str) -> datetime:
    """Convert a stored (UTC) instant to the branch's local time.

    The overnight shift runs 22:00 to 06:00, so callers must show the full date of the
    returned value, not just the time.
    """
    if value.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(ZoneInfo(branch_timezone))
