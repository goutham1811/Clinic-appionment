from __future__ import annotations

import datetime as dt


class Clock:
    """Source of 'now'. Replaced by a fake clock in tests."""

    def now(self) -> dt.datetime:
        return dt.datetime.now(dt.timezone.utc)
