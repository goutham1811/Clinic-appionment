"""Front-desk scheduling routes (plan sections 6, 9.7, 9.9) and the admin aggregate report.

Front desk only for everything under ``/staff``: admins hold no patient-level access, so
``admin`` is refused. The acting staff member and branch come from the session, never from the
request. Responses carry ids, doctor and service names, times, status and how an appointment was
created, and nothing that identifies a patient.
"""

from datetime import date, time, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app import staff_schedule as schedule
from app.auth.staff_deps import StaffSession, require_roles
from app.catalog import NotFoundError
from app.dashboard import branch_dashboard

router = APIRouter(prefix="/staff", tags=["staff"])
admin_router = APIRouter(prefix="/admin", tags=["admin"])

FrontDesk = Annotated[StaffSession, Depends(require_roles("staff"))]
AdminOnly = Annotated[StaffSession, Depends(require_roles("admin"))]

MAX_CALENDAR_DAYS = 31


class TimeOffBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_at: AwareDatetime
    end_at: AwareDatetime
    reason: Annotated[str, Field(max_length=200)] | None = None

    @model_validator(mode="after")
    def window_is_ordered(self) -> "TimeOffBody":
        if self.end_at <= self.start_at:
            raise ValueError("time off must end after it starts")
        return self


class HoursEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    weekday: Annotated[int, Field(ge=0, le=6)]
    start_time: time
    end_time: time

    @model_validator(mode="after")
    def has_length(self) -> "HoursEntry":
        if self.start_time == self.end_time:
            raise ValueError("working hours need a start and an end that differ")
        return self


class HoursBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hours: Annotated[list[HoursEntry], Field(max_length=7)]

    @model_validator(mode="after")
    def one_per_weekday(self) -> "HoursBody":
        days = [entry.weekday for entry in self.hours]
        if len(days) != len(set(days)):
            raise ValueError("one entry per weekday")
        return self


class ShiftBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shift_id: int


class MoveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    doctor_id: int
    start_at: AwareDatetime


class BookingBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_id: int
    profile_id: int
    doctor_id: int
    service_id: int
    start_at: AwareDatetime


def _refuse(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _not_found() -> HTTPException:
    """The same answer for another branch's record and a missing one (STF-05)."""
    return _refuse(404, "not_found", "Not found.")


def _conflicts(error: schedule.Conflicts) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "code": error.code,
            "message": error.message,
            "conflicts": error.conflicts,
        },
    )


def _wrong_state(error: schedule.WrongState) -> HTTPException:
    return _refuse(409, error.code, error.message)


def _invalid_range() -> HTTPException:
    return _refuse(422, "invalid_range", f"Ask for at most {MAX_CALENDAR_DAYS} days at a time.")


def _slot_unavailable() -> HTTPException:
    return _refuse(409, "slot_unavailable", "That time is not available.")


def _done(result: schedule.Done) -> dict:
    return {
        "appointment_id": result.appointment_id,
        "status": result.status,
        "start_at": result.start_at.isoformat(),
        "label": result.label,
        "patient_notified": result.patient_notified,
    }


@router.get("/doctors")
def doctors(staff: FrontDesk, request: Request) -> dict:
    return {"doctors": schedule.list_doctors(request.app.state.engine, staff)}


@router.get("/calendar")
def calendar(
    staff: FrontDesk,
    request: Request,
    date_from: date,
    date_to: date,
    doctor_id: Annotated[int | None, Query()] = None,
) -> dict:
    if date_to < date_from or date_to - date_from > timedelta(days=MAX_CALENDAR_DAYS):
        raise _invalid_range()
    rows = schedule.calendar(request.app.state.engine, staff, date_from, date_to, doctor_id)
    return {"appointments": rows}


@router.get("/doctors/{doctor_id}/time-off")
def list_time_off(doctor_id: int, staff: FrontDesk, request: Request) -> dict:
    state = request.app.state
    try:
        rows = schedule.list_time_off(state.engine, staff, doctor_id, state.clock.now())
    except schedule.NotFound:
        raise _not_found() from None
    return {"time_off": rows}


@router.post("/doctors/{doctor_id}/time-off", status_code=201)
def add_time_off(doctor_id: int, body: TimeOffBody, staff: FrontDesk, request: Request) -> dict:
    state = request.app.state
    try:
        time_off_id = schedule.add_time_off(
            state.engine,
            staff,
            doctor_id,
            body.start_at,
            body.end_at,
            body.reason,
            state.clock.now(),
        )
    except schedule.NotFound:
        raise _not_found() from None
    except schedule.Conflicts as error:
        raise _conflicts(error) from None
    return {"id": time_off_id}


@router.delete("/doctors/{doctor_id}/time-off/{time_off_id}", status_code=204)
def remove_time_off(
    doctor_id: int, time_off_id: int, staff: FrontDesk, request: Request
) -> Response:
    state = request.app.state
    try:
        schedule.remove_time_off(state.engine, staff, doctor_id, time_off_id, state.clock.now())
    except schedule.NotFound:
        raise _not_found() from None
    return Response(status_code=204)


@router.put("/doctors/{doctor_id}/working-hours")
def set_working_hours(doctor_id: int, body: HoursBody, staff: FrontDesk, request: Request) -> dict:
    state = request.app.state
    pattern = {e.weekday: (e.start_time, e.end_time) for e in body.hours}
    try:
        schedule.set_working_hours(state.engine, staff, doctor_id, pattern, state.clock.now())
    except schedule.NotFound:
        raise _not_found() from None
    except schedule.Conflicts as error:
        raise _conflicts(error) from None
    return {"status": "updated"}


@router.put("/doctors/{doctor_id}/shift")
def change_shift(doctor_id: int, body: ShiftBody, staff: FrontDesk, request: Request) -> dict:
    state = request.app.state
    try:
        schedule.change_shift(state.engine, staff, doctor_id, body.shift_id, state.clock.now())
    except schedule.NotFound:
        raise _not_found() from None
    except schedule.Conflicts as error:
        raise _conflicts(error) from None
    return {"status": "updated"}


@router.get("/appointments")
def list_appointments(
    staff: FrontDesk,
    request: Request,
    date_from: date | None = None,
    date_to: date | None = None,
    doctor_id: int | None = None,
    status: Literal["confirmed", "completed", "cancelled", "no_show"] | None = None,
) -> dict:
    """The session's own branch, by branch-local day. No patient identity (STF-09, STF-22)."""
    state = request.app.state
    if date_from is None and date_to is None:
        date_from, date_to = schedule.branch_week(state.engine, staff, state.clock.now())
    if date_from is None or date_to is None:
        raise _refuse(422, "invalid_range", "Give both dates, or neither.")
    if date_to < date_from or date_to - date_from > timedelta(days=MAX_CALENDAR_DAYS):
        raise _invalid_range()
    try:
        rows = schedule.list_appointments(
            state.engine, staff, date_from, date_to, doctor_id, status
        )
    except OverflowError:  # a day past the last one a date can hold
        raise _invalid_range() from None
    return {
        "date_from": date_from.isoformat(),
        "date_to": date_to.isoformat(),
        "appointments": rows,
    }


@router.get("/appointments/{appointment_id}")
def get_appointment(appointment_id: int, staff: FrontDesk, request: Request) -> dict:
    try:
        return schedule.get_appointment(request.app.state.engine, staff, appointment_id)
    except schedule.NotFound:
        raise _not_found() from None


@router.post("/appointments/{appointment_id}/cancel")
def cancel(appointment_id: int, staff: FrontDesk, request: Request) -> dict:
    state = request.app.state
    try:
        result = schedule.cancel_appointment(
            state.engine, state.sms, staff, appointment_id, state.clock.now()
        )
    except schedule.NotFound:
        raise _not_found() from None
    except schedule.WrongState as error:
        raise _wrong_state(error) from None
    return _done(result)


@router.post("/appointments/{appointment_id}/move")
def move(appointment_id: int, body: MoveBody, staff: FrontDesk, request: Request) -> dict:
    state = request.app.state
    try:
        result = schedule.move_appointment(
            state.engine,
            state.sms,
            staff,
            secret=state.settings.slot_token_secret,
            appointment_id=appointment_id,
            doctor_id=body.doctor_id,
            start_at=body.start_at,
            now=state.clock.now(),
        )
    except (schedule.NotFound, NotFoundError):
        raise _not_found() from None
    except schedule.WrongState as error:
        raise _wrong_state(error) from None
    except schedule.SlotUnavailable:
        raise _slot_unavailable() from None
    return _done(result)


@router.post("/appointments/{appointment_id}/no-show")
def no_show(appointment_id: int, staff: FrontDesk, request: Request) -> dict:
    state = request.app.state
    try:
        result = schedule.mark_no_show(state.engine, staff, appointment_id, state.clock.now())
    except schedule.NotFound:
        raise _not_found() from None
    except schedule.WrongState as error:
        raise _wrong_state(error) from None
    return _done(result)


@router.post("/appointments/{appointment_id}/completed")
def completed(appointment_id: int, staff: FrontDesk, request: Request) -> dict:
    """The visit took place. The no-show rate in the reports needs these beside the no-shows."""
    state = request.app.state
    try:
        result = schedule.mark_completed(state.engine, staff, appointment_id, state.clock.now())
    except schedule.NotFound:
        raise _not_found() from None
    except schedule.WrongState as error:
        raise _wrong_state(error) from None
    return _done(result)


@router.post("/bookings", status_code=201)
def book(body: BookingBody, staff: FrontDesk, request: Request) -> dict:
    state = request.app.state
    try:
        result = schedule.book_for_patient(
            state.engine,
            staff,
            secret=state.settings.slot_token_secret,
            account_id=body.account_id,
            profile_id=body.profile_id,
            doctor_id=body.doctor_id,
            service_id=body.service_id,
            start_at=body.start_at,
            now=state.clock.now(),
        )
    except (schedule.NotFound, NotFoundError):
        raise _not_found() from None
    except schedule.SlotUnavailable:
        raise _slot_unavailable() from None
    return _done(result)


@router.get("/dashboard")
def dashboard(staff: FrontDesk, request: Request) -> dict:
    """Dashboard counts for the session's own branch. Numbers only: no appointment or patient."""
    state = request.app.state
    with state.engine.connect() as conn:
        return branch_dashboard(conn, staff.branch_id, state.clock.now())


@admin_router.get("/reports/appointments")
def appointment_report(_admin: AdminOnly, request: Request) -> dict:
    """Counts and rates by branch. Aggregates only: no patient, no appointment row."""
    return schedule.appointment_report(request.app.state.engine)
