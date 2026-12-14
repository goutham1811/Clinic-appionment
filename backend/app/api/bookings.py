"""Hold and confirm a booking over HTTP (plan sections 7 and 9.1).

``POST /holds`` is ``hold_slot``. Confirm, discard and "Hold again" are the host buttons: the
chat calls them directly and they are in no agent's tool list. Every route needs a verified
patient session; the account comes from the session and a hold belongs to one account only.
"""

from typing import Annotated, Any, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app import bookings, conversations, reminders
from app.auth.deps import PatientSession, require_patient
from app.auth.sessions import utc_iso

router = APIRouter(tags=["bookings"])

Patient = Annotated[PatientSession, Depends(require_patient)]


class HoldIn(BaseModel):
    """Only a server-issued slot token and one of the caller's own profiles. No patient or time
    is named by the client."""

    model_config = ConfigDict(extra="forbid")
    slot_token: Annotated[str, Field(max_length=2000)]
    profile_id: int


class PendingActionOut(BaseModel):
    id: int
    type: str
    status: str
    profile_id: int
    profile_label: str  # "Profile 1 (child)"; names are never returned
    branch_id: int
    doctor_id: int
    doctor_name: str
    service_id: int
    service_name: str
    start_at: str  # UTC
    end_at: str
    label: str  # full date and time in branch time
    expires_at: str


class ConfirmOut(BaseModel):
    status: str
    appointment_id: int
    already_confirmed: bool
    message: str
    label: str
    doctor_name: str
    start_at: str
    end_at: str


def _out(pending: bookings.PendingAction) -> PendingActionOut:
    return PendingActionOut(
        id=pending.id,
        type=pending.type,
        status=pending.status,
        profile_id=pending.profile_id,
        profile_label=pending.profile_label,
        branch_id=pending.branch_id,
        doctor_id=pending.doctor_id,
        doctor_name=pending.doctor_name,
        service_id=pending.service_id,
        service_name=pending.service_name,
        start_at=utc_iso(pending.start_at),
        end_at=utc_iso(pending.end_at),
        label=pending.label,
        expires_at=utc_iso(pending.expires_at),
    )


def _refuse(status: int, code: str, message: str, **extra: Any) -> NoReturn:
    raise HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


def _hold_errors(error: Exception) -> NoReturn:
    """Map a refused hold to its server-authored answer."""
    if isinstance(error, bookings.InvalidSlotToken):
        _refuse(
            422,
            "invalid_slot_token",
            "That time is no longer valid. Please look at the available times again.",
        )
    if isinstance(error, bookings.ProfileNotFound | bookings.PendingActionNotFound):
        _refuse(404, "not_found", "No such booking or profile.")
    if isinstance(error, bookings.GuardianConsentRequired):
        _refuse(
            409,
            "guardian_consent_required",
            "A guardian's consent must be recorded before this profile can book.",
        )
    if isinstance(error, bookings.PendingActionExists):
        _refuse(
            409,
            "pending_action_exists",
            "You already have a booking waiting for confirmation. "
            "Please confirm or discard it first.",
            pending_action_id=error.pending_action_id,
        )
    if isinstance(error, bookings.SlotUnavailable):
        _refuse(
            409,
            "slot_unavailable",
            "Sorry, that time is no longer available. Please choose another time.",
        )
    if isinstance(error, bookings.HoldAgainNotAllowed):
        _refuse(409, "hold_again_unavailable", "That booking cannot be held again.")
    raise error


@router.post("/holds", status_code=201, response_model=PendingActionOut)
def hold_slot(body: HoldIn, request: Request, patient: Patient) -> PendingActionOut:
    state = request.app.state
    try:
        return _out(
            bookings.hold_slot(
                state.engine,
                secret=state.settings.slot_token_secret,
                session_id=patient.session_id,
                account_id=patient.account_id,
                slot_token=body.slot_token,
                profile_id=body.profile_id,
                now=state.clock.now(),
            )
        )
    except Exception as error:
        _hold_errors(error)


@router.get("/pending-action", response_model=PendingActionOut | None)
def get_pending_action(request: Request, patient: Patient) -> PendingActionOut | None:
    """The hold or staged change waiting for this account, from any device; null if none."""
    state = request.app.state
    with state.engine.connect() as conn:
        pending = bookings.current_pending_action(conn, patient.account_id, state.clock.now())
    return None if pending is None else _out(pending)


@router.post("/holds/{hold_id}/confirm", response_model=ConfirmOut)
def confirm_booking(hold_id: int, request: Request, patient: Patient) -> ConfirmOut:
    state = request.app.state
    try:
        result = bookings.confirm_booking(
            state.engine, account_id=patient.account_id, hold_id=hold_id, now=state.clock.now()
        )
    except bookings.PendingActionNotFound as error:
        _hold_errors(error)
    pending = result.pending_action
    if result.outcome != "confirmed":
        code = {"hold_expired": "hold_expired", "slot_taken": "slot_taken"}.get(
            result.outcome, "hold_discarded"
        )
        _refuse(
            409,
            code,
            result.message,
            hold_again_available=result.hold_again_available,
            pending_action_id=pending.id,
        )
    assert result.appointment_id is not None
    conversations.record_goal(
        state.engine, patient.session_id, pending.branch_id, "booking", state.clock.now()
    )
    if not result.already_confirmed:
        reminders.send_confirmation(
            state.engine, state.sms, result.appointment_id, state.clock.now()
        )
    return ConfirmOut(
        status="confirmed",
        appointment_id=result.appointment_id,
        already_confirmed=result.already_confirmed,
        message=result.message,
        label=pending.label,
        doctor_name=pending.doctor_name,
        start_at=utc_iso(pending.start_at),
        end_at=utc_iso(pending.end_at),
    )


@router.post("/holds/{hold_id}/discard", response_model=PendingActionOut)
def discard_hold(hold_id: int, request: Request, patient: Patient) -> PendingActionOut:
    """Discard a hold. Idempotent: a hold that is already settled (confirmed, discarded or
    expired) is returned as it is with 200, and a confirmed booking is never undone (#116)."""
    state = request.app.state
    try:
        return _out(
            bookings.release_hold(
                state.engine,
                account_id=patient.account_id,
                hold_id=hold_id,
                now=state.clock.now(),
            )
        )
    except Exception as error:
        _hold_errors(error)


@router.post("/holds/{hold_id}/hold-again", status_code=201, response_model=PendingActionOut)
def hold_again(hold_id: int, request: Request, patient: Patient) -> PendingActionOut:
    state = request.app.state
    try:
        return _out(
            bookings.hold_again(
                state.engine,
                secret=state.settings.slot_token_secret,
                account_id=patient.account_id,
                hold_id=hold_id,
                now=state.clock.now(),
            )
        )
    except Exception as error:
        _hold_errors(error)
