"""The availability engine (plan sections 6 and 7; decisions D1, D5, D7, D18).

Availability is computed on demand; there is no slots table. For each doctor who offers the
service at the branch, open times are:

    working hours (the weekly pattern, in branch time)
    minus time off
    minus confirmed appointments (each followed by its service's buffer)
    minus live pending reservations (``expires_at`` is checked on every read)

Start times fall on a 15-minute grid, an appointment must finish inside the doctor's shift,
a time must be at least ``min_notice_hours`` away and no more than ``booking_window_days``
ahead (both from the ``policies`` table). Every open time comes back as a signed slot token
bound to the asking session. The overnight shift runs 22:00 to 06:00: a time after midnight
belongs to the shift that began the evening before, but it keeps its real date.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, text

from app.catalog import NotFoundError, policy_value
from app.slot_tokens import SlotClaims, issue_slot_token

GRID_MINUTES = 15
MAX_RANGE_DAYS = 31
DEFAULT_LIMIT = 100
MAX_LIMIT = 200
MINUTES_PER_DAY = 24 * 60

# Named parts of the day, as (from, to) in branch time. ``night`` runs past midnight.
TIME_OF_DAY = {
    "morning": (time(6, 0), time(12, 0)),
    "afternoon": (time(12, 0), time(17, 0)),
    "evening": (time(17, 0), time(22, 0)),
    "night": (time(22, 0), time(6, 0)),
}


@dataclass(frozen=True)
class TimeWindow:
    """A local time-of-day window. ``to_time`` earlier than ``from_time`` crosses midnight."""

    from_time: time
    to_time: time

    def contains(self, value: time) -> bool:
        if self.from_time < self.to_time:
            return self.from_time <= value < self.to_time
        return value >= self.from_time or value < self.to_time

    def segments(self) -> list[tuple[int, int]]:
        start, end = _minutes(self.from_time), _minutes(self.to_time)
        if start < end:
            return [(start, end)]
        return [(start, MINUTES_PER_DAY), (0, end)]


@dataclass
class OpenSlot:
    doctor_id: int
    doctor_name: str
    start_at: datetime
    end_at: datetime
    start_local: datetime
    end_local: datetime
    label: str
    expires_at: datetime
    slot_token: str


@dataclass
class Coverage:
    """Enough for the assistant to say plainly when no doctor works at the requested hour."""

    has_cover: bool
    reason: str | None = None  # "no_doctors" | "no_cover_at_requested_time"
    message: str | None = None
    requested: dict[str, str] | None = None
    cover_hours: list[dict[str, str]] = field(default_factory=list)


@dataclass
class AvailabilityResult:
    branch_id: int
    service_id: int
    timezone: str
    date_from: date
    date_to: date
    slots: list[OpenSlot]
    truncated: bool
    coverage: Coverage


def _minutes(value: time) -> int:
    return value.hour * 60 + value.minute


def _hhmm(value: time) -> str:
    return value.strftime("%H:%M")


def _overlap(a: list[tuple[int, int]], b: list[tuple[int, int]]) -> bool:
    return any(a_start < b_end and b_start < a_end for a_start, a_end in a for b_start, b_end in b)


def _round_up_to_grid(value: datetime) -> datetime:
    """Round a local time up to the next 15-minute mark."""
    floor = value.replace(
        minute=value.minute - value.minute % GRID_MINUTES, second=0, microsecond=0
    )
    return floor if floor == value else floor + timedelta(minutes=GRID_MINUTES)


def _label(local: datetime) -> str:
    """The full date is always stated: an overnight time may fall on the next calendar day."""
    return f"{local:%A} {local.day} {local:%B %Y}, {local:%H:%M} {local.tzname()}"


def _coverage(working: list[tuple[int, int, time, time]], window: TimeWindow | None) -> Coverage:
    """Does any doctor's weekly pattern reach the requested hours?"""
    hours = sorted({(start, end) for _, _, start, end in working})
    cover_hours = [{"from_time": _hhmm(start), "to_time": _hhmm(end)} for start, end in hours]
    if not hours:  # doctors exist for the service but none has any working hours (#116)
        return Coverage(has_cover=False, reason="no_doctors")
    if window is None:
        return Coverage(has_cover=True, cover_hours=cover_hours)
    for start, end in hours:
        if _overlap(window.segments(), TimeWindow(start, end).segments()):
            return Coverage(has_cover=True, cover_hours=cover_hours)
    requested = {"from_time": _hhmm(window.from_time), "to_time": _hhmm(window.to_time)}
    listed = ", ".join(f"{h['from_time']} to {h['to_time']}" for h in cover_hours)
    return Coverage(
        has_cover=False,
        reason="no_cover_at_requested_time",
        message=(
            f"No doctor for this service works at this branch between {requested['from_time']} "
            f"and {requested['to_time']}. Doctors work {listed}."
        ),
        requested=requested,
        cover_hours=cover_hours,
    )


def get_availability(
    conn: Connection,
    *,
    secret: str,
    session_id: str,
    now: datetime,
    branch_id: int,
    service_id: int,
    date_from: date,
    date_to: date,
    doctor_id: int | None = None,
    window: TimeWindow | None = None,
    limit: int = DEFAULT_LIMIT,
    exclude_appointment_id: int | None = None,
) -> AvailabilityResult:
    """Open times (as signed slot tokens) for a service at a branch.

    ``date_from`` and ``date_to`` are branch-local dates, both inclusive. Raises
    ``NotFoundError`` for an unknown branch, service or doctor. ``exclude_appointment_id`` leaves
    one appointment out of the busy times, so that appointment can be moved over its own slot.
    """
    limit = max(1, min(limit, MAX_LIMIT))
    branch = conn.execute(
        text("SELECT timezone FROM branches WHERE id = :b AND active"), {"b": branch_id}
    ).one_or_none()
    if branch is None:
        raise NotFoundError(f"branch {branch_id}")
    service = conn.execute(
        text("SELECT duration_min, buffer_min FROM services WHERE id = :s AND active"),
        {"s": service_id},
    ).one_or_none()
    if service is None:
        raise NotFoundError(f"service {service_id}")
    tz = ZoneInfo(branch.timezone)
    duration = timedelta(minutes=service.duration_min)
    buffer = timedelta(minutes=service.buffer_min)

    doctors = {
        row.id: row.display_name
        for row in conn.execute(
            text(
                "SELECT d.id, d.display_name FROM doctors d "
                "JOIN doctor_services ds ON ds.doctor_id = d.id AND ds.service_id = :s "
                "WHERE d.active AND d.branch_id = :b ORDER BY d.display_name, d.id"
            ),
            {"s": service_id, "b": branch_id},
        )
    }
    if doctor_id is not None and doctor_id not in doctors:
        raise NotFoundError(f"doctor {doctor_id} for this service at this branch")

    def result(slots: list[OpenSlot], truncated: bool, coverage: Coverage) -> AvailabilityResult:
        return AvailabilityResult(
            branch_id, service_id, branch.timezone, date_from, date_to, slots, truncated, coverage
        )

    if not doctors:
        return result([], False, Coverage(has_cover=False, reason="no_doctors"))

    # Cover is judged across every doctor who could take the booking, before any doctor filter.
    patterns = [
        (row.doctor_id, row.weekday, row.start_time, row.end_time)
        for row in conn.execute(
            text(
                "SELECT doctor_id, weekday, start_time, end_time FROM working_hours "
                "WHERE doctor_id = ANY(:ids) ORDER BY doctor_id, weekday"
            ),
            {"ids": list(doctors)},
        )
    ]
    coverage = _coverage(patterns, window)
    if not coverage.has_cover:
        return result([], False, coverage)

    if doctor_id is not None:
        patterns = [p for p in patterns if p[0] == doctor_id]
    scope = [doctor_id] if doctor_id is not None else list(doctors)

    window_days = int(policy_value(conn, "booking_window_days"))
    notice = timedelta(hours=float(policy_value(conn, "min_notice_hours")))
    token_ttl = timedelta(minutes=float(policy_value(conn, "slot_token_minutes")))
    last_day = now.astimezone(tz).date() + timedelta(days=window_days)
    earliest = now + notice
    first_day, final_day = date_from, min(date_to, last_day)
    if final_day < first_day:
        return result([], False, coverage)

    weekly: dict[int, dict[int, tuple[time, time]]] = defaultdict(dict)
    for doc, weekday, start, end in patterns:
        weekly[doc][weekday] = (start, end)

    # Shifts that can touch the range: those starting from the evening before ``first_day``.
    shifts: list[tuple[int, datetime, datetime]] = []
    for doc, by_weekday in weekly.items():
        day = first_day - timedelta(days=1)
        while day <= final_day:
            if day.weekday() in by_weekday:
                start, end = by_weekday[day.weekday()]
                shift_start = datetime.combine(day, start, tzinfo=tz)
                end_day = day + timedelta(days=1) if end <= start else day
                shifts.append((doc, shift_start, datetime.combine(end_day, end, tzinfo=tz)))
            day += timedelta(days=1)
    if not shifts:
        return result([], False, coverage)

    span_start = min(s[1] for s in shifts).astimezone(UTC)
    span_end = max(s[2] for s in shifts).astimezone(UTC)
    busy = _busy_intervals(conn, scope, now, span_start, span_end, exclude_appointment_id)
    time_off = _time_off(conn, scope, span_start, span_end)

    found: list[tuple[datetime, int, datetime]] = []
    for doc, shift_start, shift_end in shifts:
        candidate = _round_up_to_grid(shift_start)
        while candidate + duration <= shift_end:
            start_utc = candidate.astimezone(UTC)
            end_utc = start_utc + duration
            if (
                first_day <= candidate.date() <= final_day
                and start_utc >= earliest
                and (window is None or window.contains(candidate.time()))
                and not _collides(busy[doc], start_utc, end_utc + buffer)
                and not _collides(time_off[doc], start_utc, end_utc)
            ):
                found.append((start_utc, doc, end_utc))
            candidate += timedelta(minutes=GRID_MINUTES)

    found.sort(key=lambda item: (item[0], doctors[item[1]], item[1]))
    truncated = len(found) > limit
    slots = []
    for start_utc, doc, end_utc in found[:limit]:
        local = start_utc.astimezone(tz)
        token = issue_slot_token(
            secret,
            session_id,
            SlotClaims(branch_id, doc, service_id, start_utc, end_utc),
            now=now,
            ttl=token_ttl,
        )
        slots.append(
            OpenSlot(
                doctor_id=doc,
                doctor_name=doctors[doc],
                start_at=start_utc,
                end_at=end_utc,
                start_local=local,
                end_local=end_utc.astimezone(tz),
                label=_label(local),
                expires_at=datetime.fromtimestamp(int((now + token_ttl).timestamp()), UTC),
                slot_token=token,
            )
        )
    return result(slots, truncated, coverage)


Interval = tuple[datetime, datetime]


def _collides(intervals: list[Interval], start: datetime, end: datetime) -> bool:
    return any(start < busy_end and busy_start < end for busy_start, busy_end in intervals)


def _busy_intervals(
    conn: Connection,
    doctor_ids: list[int],
    now: datetime,
    span_start: datetime,
    span_end: datetime,
    exclude_appointment_id: int | None = None,
) -> dict[int, list[Interval]]:
    """Confirmed appointments and live pending reservations, each followed by its buffer."""
    busy: dict[int, list[Interval]] = defaultdict(list)
    rows: list[Any] = list(
        conn.execute(
            text(
                "SELECT a.doctor_id, a.start_at, a.end_at, s.buffer_min FROM appointments a "
                "JOIN services s ON s.id = a.service_id "
                "WHERE a.doctor_id = ANY(:ids) AND a.status <> 'cancelled' "
                "AND a.start_at < :span_end AND a.end_at > :span_start - interval '1 day' "
                "AND a.id IS DISTINCT FROM :skip"
            ),
            {
                "ids": doctor_ids,
                "span_start": span_start,
                "span_end": span_end,
                "skip": exclude_appointment_id,
            },
        )
    )
    rows += conn.execute(
        text(
            "SELECT p.doctor_id, p.start_at, p.end_at, COALESCE(s.buffer_min, 0) AS buffer_min "
            "FROM pending_actions p LEFT JOIN services s ON s.id = p.service_id "
            "WHERE p.doctor_id = ANY(:ids) AND p.status = 'pending' AND p.start_at IS NOT NULL "
            "AND p.expires_at > :now "
            "AND p.start_at < :span_end AND p.end_at > :span_start - interval '1 day'"
        ),
        {"ids": doctor_ids, "now": now, "span_start": span_start, "span_end": span_end},
    )
    for row in rows:
        busy[row.doctor_id].append((row.start_at, row.end_at + timedelta(minutes=row.buffer_min)))
    return busy


def _time_off(
    conn: Connection, doctor_ids: list[int], span_start: datetime, span_end: datetime
) -> dict[int, list[Interval]]:
    off: dict[int, list[Interval]] = defaultdict(list)
    for row in conn.execute(
        text(
            "SELECT doctor_id, start_at, end_at FROM time_off "
            "WHERE doctor_id = ANY(:ids) AND start_at < :span_end AND end_at > :span_start"
        ),
        {"ids": doctor_ids, "span_start": span_start, "span_end": span_end},
    ):
        off[row.doctor_id].append((row.start_at, row.end_at))
    return off
