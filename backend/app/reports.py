"""Aggregate admin reports per branch and overall (plan 9.8, issue #52).

Counts and rates only: no patient, profile, account, phone or message text is read into the
result. A period is a range of branch-local dates, end exclusive, so each branch is cut at its
own midnight. Definitions:

- utilization = booked minutes (confirmed, completed and no-show appointments; cancelled time is
  free again) over available minutes (every active doctor's working-hours minutes on each weekday
  that falls in the period; time off is not subtracted).
- cancellation rate = cancelled / all appointments starting in the period.
- no-show rate = no-show / (completed + no-show).
- containment rate (D37): over verified conversations (one patient session each) that were not
  an urgent or patient-requested handoff, the share that reached a goal (a confirmed booking,
  reschedule or cancellation, or a completed FAQ answer) without opening any handoff. Urgent and
  patient-requested handoffs are reported on their own lines, as is anonymous FAQ, which is a
  count of anonymous FAQ answers, not sessions: one visitor asking three questions counts three,
  whether or not they keep the same anonymous session token between messages.
- anonymous urgent = urgent messages sent without signing in, by what flagged them (the keyword
  pre-screen, the classifier or an agent model). Messages, not people. An event with no
  known branch is in ``anonymous_urgent_no_branch`` and in the overall count, dated in the clinic's
  timezone; both leave it out when one branch is asked for. There is no rate: nothing stores how
  many anonymous messages each branch received in a day.
- All rates are None when the denominator is zero.
"""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, text

from app import anonymous_urgent


def _rate(numerator: int, denominator: int) -> float | None:
    return None if denominator == 0 else numerator / denominator


def _block(raw: dict) -> dict:
    b = raw["bookings"]
    c = raw["containment"]
    eligible = c["verified_conversations"] - c["urgent_handoffs"] - c["patient_requested_handoffs"]
    return {
        "bookings": b,
        "utilization": {
            **raw["utilization"],
            "rate": _rate(
                raw["utilization"]["booked_minutes"], raw["utilization"]["available_minutes"]
            ),
        },
        "cancellation_rate": _rate(b["cancelled"], b["total"]),
        "no_show_rate": _rate(b["no_show"], b["completed"] + b["no_show"]),
        "handoffs": raw["handoffs"],
        "containment": {**c, "counted_in_rate": eligible, "rate": _rate(c["contained"], eligible)},
        "anonymous_faq": raw["anonymous_faq"],
        "anonymous_urgent": raw["anonymous_urgent"],
    }


def _available_minutes(rows, start: date, end: date) -> int:
    days = [0] * 7
    for offset in range((end - start).days):
        days[(start + timedelta(days=offset)).weekday()] += 1
    total = 0
    for weekday, start_time, end_time in rows:
        minutes = (
            datetime.combine(date.min, end_time) - datetime.combine(date.min, start_time)
        ).total_seconds() // 60
        if minutes <= 0:  # a shift that crosses midnight, such as 22:00 to 06:00
            minutes += 24 * 60
        total += int(minutes) * days[weekday]
    return total


def _period(branch_id: int, tz: str, start: date, end: date) -> dict:
    """Query parameters for the branch-local dates [start, end), cut at the branch's midnight."""
    zone = ZoneInfo(tz)
    lo = datetime.combine(start, time.min, tzinfo=zone)
    hi = datetime.combine(end, time.min, tzinfo=zone)
    return {"b": branch_id, "lo": lo, "hi": hi}


def appointment_counts(conn, branch_id: int, tz: str, start: date, end: date) -> dict:
    """Appointments starting in the period, by status. The dashboard uses this too."""
    counts = {
        row.status: row.n
        for row in conn.execute(
            text(
                "SELECT status, count(*) AS n FROM appointments "
                "WHERE branch_id = :b AND start_at >= :lo AND start_at < :hi GROUP BY status"
            ),
            _period(branch_id, tz, start, end),
        )
    }
    return {
        "total": sum(counts.values()),
        **{s: counts.get(s, 0) for s in ("confirmed", "completed", "cancelled", "no_show")},
    }


def _branch_raw(conn, branch_id: int, tz: str, start: date, end: date) -> dict:
    p = _period(branch_id, tz, start, end)
    booked = conn.execute(
        text(
            "SELECT COALESCE(sum(EXTRACT(EPOCH FROM (end_at - start_at)) / 60), 0) "
            "FROM appointments WHERE branch_id = :b AND start_at >= :lo AND start_at < :hi "
            "AND status <> 'cancelled'"
        ),
        p,
    ).scalar_one()
    hours = conn.execute(
        text(
            "SELECT w.weekday, w.start_time, w.end_time FROM working_hours w "
            "JOIN doctors d ON d.id = w.doctor_id WHERE d.branch_id = :b AND d.active"
        ),
        {"b": branch_id},
    ).all()
    by_reason = {
        row.reason_code: row.n
        for row in conn.execute(
            text(
                "SELECT reason_code, count(*) AS n FROM handoffs "
                "WHERE branch_id = :b AND opened_at >= :lo AND opened_at < :hi "
                "GROUP BY reason_code"
            ),
            p,
        )
    }
    verified = conn.execute(
        text(
            "SELECT count(*) AS total, "
            "count(*) FILTER (WHERE goal IS NOT NULL AND handoff_kind IS NULL) AS contained, "
            "count(*) FILTER (WHERE handoff_kind = 'urgent') AS urgent, "
            "count(*) FILTER (WHERE handoff_kind = 'patient_requested') AS requested "
            "FROM conversation_outcomes WHERE branch_id = :b AND verified "
            "AND started_at >= :lo AND started_at < :hi"
        ),
        p,
    ).one()
    anonymous = conn.execute(
        text(
            "SELECT coalesce(sum(faq_answers), 0) FROM conversation_outcomes "
            "WHERE branch_id = :b AND NOT verified AND started_at >= :lo AND started_at < :hi"
        ),
        p,
    ).scalar_one()
    return {
        "bookings": appointment_counts(conn, branch_id, tz, start, end),
        "utilization": {
            "booked_minutes": int(booked),
            "available_minutes": _available_minutes(hours, start, end),
        },
        "handoffs": {"total": sum(by_reason.values()), "by_reason": by_reason},
        "containment": {
            "verified_conversations": verified.total,
            "contained": verified.contained,
            "urgent_handoffs": verified.urgent,
            "patient_requested_handoffs": verified.requested,
        },
        # answers, not sessions: each answer adds one to its session's faq_answers
        "anonymous_faq": {"answers": anonymous},
        "anonymous_urgent": anonymous_urgent.read(conn, branch_id, start, end),
    }


def _add(a: dict, b: dict) -> dict:
    """Sum two nested count dicts; a key missing from one side counts as zero."""
    out = {}
    for key in a.keys() | b.keys():
        x, y = a.get(key, 0), b.get(key, 0)
        out[key] = _add(x or {}, y or {}) if isinstance(x, dict) or isinstance(y, dict) else x + y
    return out


def build_report(engine: Engine, start: date, end: date, branch_id: int | None = None) -> dict:
    with engine.connect() as conn:
        branches = conn.execute(
            text(
                "SELECT id, name, timezone FROM branches "
                "WHERE (CAST(:b AS bigint) IS NULL OR id = :b) ORDER BY id"
            ),
            {"b": branch_id},
        ).all()
        raws = [(row, _branch_raw(conn, row.id, row.timezone, start, end)) for row in branches]
        no_branch = None if branch_id is not None else anonymous_urgent.read(conn, None, start, end)
    overall: dict = {}
    for _, raw in raws:
        overall = _add(overall, raw) if overall else raw
    if not overall:
        overall = _branch_raw_empty()
    if no_branch is not None:
        overall = _add(overall, {"anonymous_urgent": no_branch})
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "branches": [{"branch_id": row.id, "name": row.name, **_block(raw)} for row, raw in raws],
        "overall": _block(overall),
        "anonymous_urgent_no_branch": no_branch,
    }


def _branch_raw_empty() -> dict:
    return {
        "bookings": {"total": 0, "confirmed": 0, "completed": 0, "cancelled": 0, "no_show": 0},
        "utilization": {"booked_minutes": 0, "available_minutes": 0},
        "handoffs": {"total": 0, "by_reason": {}},
        "containment": {
            "verified_conversations": 0,
            "contained": 0,
            "urgent_handoffs": 0,
            "patient_requested_handoffs": 0,
        },
        "anonymous_faq": {"answers": 0},
        "anonymous_urgent": anonymous_urgent.empty(),
    }
