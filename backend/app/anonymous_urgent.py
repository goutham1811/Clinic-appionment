"""Anonymous-urgent counts per branch and day (plan D45, D53; issue #192).

An urgent message from someone who has not signed in opens no ticket, so this count is its only
lasting trace. One row per day, branch and stage (what flagged it: the keyword pre-screen, the
urgency classifier, or an agent model). Counts only: no message text, address, phone or
session is taken here, so none can be stored.
"""

import logging
from datetime import date, datetime
from typing import Any

from sqlalchemy import Connection, Engine, text

log = logging.getLogger(__name__)

STAGES = ("keyword", "classifier", "model")
CLINIC_TIMEZONE = "Asia/Kolkata"  # the day of an event with no known branch
WRITE_LIMIT_MS = 500
_MAX_ID = 2**63 - 1


def _branch_number(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 0 < number <= _MAX_ID else None


def record(engine: Engine, branch_id: Any, stage: str, now: datetime) -> None:
    """Add one event on the branch's own date. A missing or unknown branch is stored as NULL.

    Never raises, and gives up after ``WRITE_LIMIT_MS`` on a locked or slow table: this runs before
    the emergency guidance is shown, and must not hold it back. The event is then not counted.
    """
    try:
        with engine.begin() as conn:
            conn.execute(text(f"SET LOCAL lock_timeout = {WRITE_LIMIT_MS}"))
            conn.execute(text(f"SET LOCAL statement_timeout = {WRITE_LIMIT_MS}"))
            conn.execute(
                text(
                    "INSERT INTO anonymous_urgent_counts (day, branch_id, stage, count) "
                    "SELECT (CAST(:now AS timestamptz) "
                    "AT TIME ZONE COALESCE(b.timezone, :tz))::date, b.id, :stage, 1 "
                    "FROM (SELECT 1) AS event "
                    "LEFT JOIN branches b ON b.id = CAST(:b AS bigint) "
                    "ON CONFLICT (day, COALESCE(branch_id, 0), stage) "
                    "DO UPDATE SET count = anonymous_urgent_counts.count + 1"
                ),
                {"now": now, "tz": CLINIC_TIMEZONE, "stage": stage, "b": _branch_number(branch_id)},
            )
    except Exception as exc:
        log.error("anonymous_urgent_count_failed error=%s", type(exc).__name__)


def empty() -> dict[str, Any]:
    return {"total": 0, "by_stage": dict.fromkeys(STAGES, 0)}


def read(conn: Connection, branch_id: int | None, start: date, end: date) -> dict[str, Any]:
    """The counts for one branch, or for events with no known branch, on dates [start, end)."""
    found = {
        row.stage: row.n
        for row in conn.execute(
            text(
                "SELECT stage, sum(count) AS n FROM anonymous_urgent_counts "
                "WHERE branch_id IS NOT DISTINCT FROM CAST(:b AS bigint) "
                "AND day >= :start AND day < :end GROUP BY stage"
            ),
            {"b": branch_id, "start": start, "end": end},
        )
    }
    by_stage = {stage: int(found.get(stage, 0)) for stage in STAGES}
    return {"total": sum(by_stage.values()), "by_stage": by_stage}
