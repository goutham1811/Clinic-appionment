"""``get_availability`` over HTTP: open times as signed, session-bound slot tokens.

A scheduling route: only a verified patient session reaches it (plan section 7.1, D6)."""

from datetime import date, datetime, time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import Connection

from app import availability as engine
from app.api.deps import db_conn, not_found
from app.auth.deps import PatientSession, require_patient
from app.catalog import NotFoundError

router = APIRouter(tags=["availability"])


class SlotOut(BaseModel):
    slot_token: str
    doctor_id: int
    doctor_name: str
    start_at: datetime  # UTC
    end_at: datetime  # UTC
    start_local: str  # branch time with its offset
    end_local: str
    label: str  # full date and time in branch time, e.g. "Tuesday 3 March 2026, 00:30 IST"
    expires_at: datetime


class CoverHours(BaseModel):
    from_time: str
    to_time: str


class CoverageOut(BaseModel):
    has_cover: bool
    reason: Literal["no_doctors", "no_cover_at_requested_time"] | None = None
    message: str | None = None
    requested: CoverHours | None = None
    cover_hours: list[CoverHours]


class AvailabilityOut(BaseModel):
    branch_id: int
    service_id: int
    timezone: str
    date_from: date
    date_to: date
    slots: list[SlotOut]
    truncated: bool
    coverage: CoverageOut


@router.get("/availability", response_model=AvailabilityOut)
def get_availability(
    request: Request,
    session: Annotated[PatientSession, Depends(require_patient)],
    conn: Annotated[Connection, Depends(db_conn)],
    branch_id: int,
    service_id: int,
    date_from: date,
    date_to: date | None = None,
    doctor_id: int | None = None,
    time_of_day: Literal["morning", "afternoon", "evening", "night"] | None = None,
    from_time: time | None = None,
    to_time: time | None = None,
    limit: Annotated[int, Query(ge=1, le=engine.MAX_LIMIT)] = engine.DEFAULT_LIMIT,
) -> AvailabilityOut:
    """Dates are in branch time. ``time_of_day`` (or ``from_time`` with ``to_time``) narrows the
    times; ``to_time`` earlier than ``from_time`` crosses midnight."""
    date_to = date_to or date_from
    if date_to < date_from or (date_to - date_from).days >= engine.MAX_RANGE_DAYS:
        raise HTTPException(
            status_code=422,
            detail=f"date_to must not be before date_from, and at most {engine.MAX_RANGE_DAYS} "
            "days can be asked for at once",
        )
    if time_of_day and (from_time or to_time):
        raise HTTPException(422, "Use time_of_day or from_time with to_time, not both")
    window = None
    if time_of_day:
        window = engine.TimeWindow(*engine.TIME_OF_DAY[time_of_day])
    elif from_time or to_time:
        if not (from_time and to_time) or from_time == to_time:
            raise HTTPException(422, "from_time and to_time must both be given and differ")
        window = engine.TimeWindow(from_time, to_time)

    state = request.app.state
    try:
        result = engine.get_availability(
            conn,
            secret=state.settings.slot_token_secret,
            session_id=str(session.session_id),  # tokens are bound to the server session
            now=state.clock.now(),
            branch_id=branch_id,
            service_id=service_id,
            date_from=date_from,
            date_to=date_to,
            doctor_id=doctor_id,
            window=window,
            limit=limit,
        )
    except NotFoundError as error:
        raise not_found(error) from None
    return AvailabilityOut(
        branch_id=result.branch_id,
        service_id=result.service_id,
        timezone=result.timezone,
        date_from=result.date_from,
        date_to=result.date_to,
        slots=[
            SlotOut(
                slot_token=s.slot_token,
                doctor_id=s.doctor_id,
                doctor_name=s.doctor_name,
                start_at=s.start_at,
                end_at=s.end_at,
                start_local=s.start_local.isoformat(),
                end_local=s.end_local.isoformat(),
                label=s.label,
                expires_at=s.expires_at,
            )
            for s in result.slots
        ],
        truncated=result.truncated,
        coverage=CoverageOut(
            has_cover=result.coverage.has_cover,
            reason=result.coverage.reason,
            message=result.coverage.message,
            requested=CoverHours(**result.coverage.requested)
            if result.coverage.requested
            else None,
            cover_hours=[CoverHours(**h) for h in result.coverage.cover_hours],
        ),
    )
