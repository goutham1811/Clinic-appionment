"""Reschedule and cancel over HTTP (plan sections 7 and 9.3, 9.4).

Staging is ``request_reschedule`` and ``request_cancel``. Confirm and discard are the host
buttons: the chat calls them directly and they are in no agent's tool list. The account comes
from the verified session; the client names an appointment it owns and, for a reschedule, a
server-issued slot token, never a patient or a time.
"""

from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from app import bookings, changes, conversations, waitlist
from app.api.bookings import Patient, PendingActionOut, _hold_errors, _out, _refuse
from app.auth.sessions import utc_iso

router = APIRouter(tags=["changes"])


class RescheduleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slot_token: Annotated[str, Field(max_length=2000)]


class ChangeConfirmOut(BaseModel):
    status: str
    type: str
    appointment_id: int
    already_confirmed: bool
    message: str
    label: str
    doctor_name: str
    start_at: str
    end_at: str


def _errors(error: Exception) -> None:
    if isinstance(error, changes.AppointmentNotFound | changes.PendingActionNotFound):
        _refuse(404, "not_found", "No such appointment or request.")
    if isinstance(error, changes.NotChangeable):
        _refuse(
            409,
            "not_changeable",
            "This appointment has already started or is no longer booked, so it cannot be changed.",
        )
    if isinstance(error, changes.RescheduleLimitReached):
        _refuse(
            409,
            "reschedule_limit_reached",
            "This appointment has already been rescheduled the most times allowed. "
            "You can cancel it and book a new one instead.",
        )
    if isinstance(error, bookings.PendingActionExists):
        _refuse(
            409,
            "pending_action_exists",
            "You already have a request waiting for confirmation. Please confirm or discard it "
            "first.",
            pending_action_id=error.pending_action_id,
        )
    _hold_errors(error)


@router.post(
    "/appointments/{appointment_id}/reschedule", status_code=201, response_model=PendingActionOut
)
def request_reschedule(
    appointment_id: int, body: RescheduleIn, request: Request, patient: Patient
) -> PendingActionOut:
    state = request.app.state
    try:
        return _out(
            changes.request_reschedule(
                state.engine,
                secret=state.settings.slot_token_secret,
                session_id=patient.session_id,
                account_id=patient.account_id,
                appointment_id=appointment_id,
                slot_token=body.slot_token,
                now=state.clock.now(),
            )
        )
    except Exception as error:
        _errors(error)


@router.post(
    "/appointments/{appointment_id}/cancel", status_code=201, response_model=PendingActionOut
)
def request_cancel(appointment_id: int, request: Request, patient: Patient) -> PendingActionOut:
    state = request.app.state
    try:
        return _out(
            changes.request_cancel(
                state.engine,
                account_id=patient.account_id,
                appointment_id=appointment_id,
                now=state.clock.now(),
            )
        )
    except Exception as error:
        _errors(error)


@router.post("/pending-actions/{pending_id}/confirm", response_model=ChangeConfirmOut)
def confirm_change(pending_id: int, request: Request, patient: Patient) -> ChangeConfirmOut:
    state = request.app.state
    try:
        result = changes.confirm_change(
            state.engine,
            account_id=patient.account_id,
            pending_id=pending_id,
            now=state.clock.now(),
        )
    except Exception as error:
        _errors(error)
    pending = result.pending_action
    if result.outcome == "confirmed" and result.freed is not None and not result.already_confirmed:
        waitlist.offer_freed_time(state.engine, state.sms, result.freed, state.clock.now())
    if result.outcome != "confirmed":
        _refuse(
            409,
            f"request_{result.outcome}",
            result.message,
            pending_action_id=pending.id,
        )
    assert result.appointment_id is not None
    conversations.record_goal(
        state.engine,
        patient.session_id,
        pending.branch_id,
        "cancellation" if pending.type == "cancel" else "reschedule",
        state.clock.now(),
    )
    return ChangeConfirmOut(
        status="confirmed",
        type=pending.type,
        appointment_id=result.appointment_id,
        already_confirmed=result.already_confirmed,
        message=result.message,
        label=pending.label,
        doctor_name=pending.doctor_name,
        start_at=utc_iso(pending.start_at),
        end_at=utc_iso(pending.end_at),
    )


@router.post("/pending-actions/{pending_id}/discard", response_model=PendingActionOut)
def discard_change(pending_id: int, request: Request, patient: Patient) -> PendingActionOut:
    state = request.app.state
    try:
        return _out(
            changes.discard_change(
                state.engine,
                account_id=patient.account_id,
                pending_id=pending_id,
                now=state.clock.now(),
            )
        )
    except Exception as error:
        _errors(error)
