"""Handoff routes (plan sections 6 and 8.6): the patient's ticket and thread, and the staff inbox,
ticket view and reply.

Patient routes need a verified session, except that an anonymous caller who asks for a handoff
gets the branch phone number and an OTP offer instead of a bare refusal (D13). The identity of
the patient always comes from the session. Staff only reach tickets of their own branch.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import handoffs
from app.auth.deps import PatientSession, require_patient
from app.auth.staff_deps import StaffSession, require_roles

router = APIRouter(prefix="/handoffs", tags=["handoffs"])
staff_router = APIRouter(prefix="/staff/handoffs", tags=["handoffs"])

Patient = Annotated[PatientSession, Depends(require_patient)]
Staff = Annotated[StaffSession, Depends(require_roles("staff"))]

MAX_SUMMARY = 500
MAX_MESSAGE = 2000


class CreateBody(BaseModel):
    """No field names a patient: the account comes from the session."""

    model_config = ConfigDict(extra="forbid")
    branch_id: int | None = None
    reason_code: handoffs.ReasonCode
    source_agent: handoffs.SourceAgent
    summary: Annotated[str | None, Field(max_length=MAX_SUMMARY)] = None
    priority: handoffs.Priority = "normal"

    @field_validator("summary")
    @classmethod
    def blank_summary_is_none(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


class UrgentBody(BaseModel):
    """The triggering message and, optionally, a branch. No field names a patient."""

    model_config = ConfigDict(extra="forbid")
    branch_id: int | None = None
    message: Annotated[str, Field(max_length=MAX_MESSAGE)]

    @field_validator("message")
    @classmethod
    def message_has_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("a message needs some text")
        return value


class MessageBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: Annotated[str, Field(max_length=MAX_MESSAGE)]

    @field_validator("body")
    @classmethod
    def body_has_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("a message needs some text")
        return value


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _verification_required(request: Request, branch_id: int | None) -> HTTPException:
    """No ticket without a verified phone: show the branch phone and offer to verify by OTP."""
    return HTTPException(
        status_code=401,
        detail={
            "code": "verification_required",
            "message": "Please verify your phone number so we can open a request for you, "
            "or call the branch.",
            "offer_otp": True,
            "branches": handoffs.anonymous_branches(request.app.state.engine, branch_id),
        },
        headers={"WWW-Authenticate": "Bearer"},
    )


def _patient_or_anonymous(request: Request) -> PatientSession | None:
    try:
        return require_patient(request)
    except HTTPException as refused:
        if refused.detail["code"] == "unauthenticated":
            return None
        raise  # an expired session is told to verify again


@router.post("", status_code=201)
def create_handoff(body: CreateBody, request: Request, response: Response) -> dict:
    patient = _patient_or_anonymous(request)
    if patient is None:
        raise _verification_required(request, body.branch_id)
    state = request.app.state
    try:
        if body.priority == "urgent":  # an urgent ticket is an escalation event (D52)
            urgent = handoffs.escalate_urgent(
                state.engine,
                state.sms,
                state.metrics,
                patient.account_id,
                state.clock.now(),
                branch_id=body.branch_id,
                reason_code=body.reason_code,
                source_agent=body.source_agent,
                summary=body.summary,
                update_summary=True,
            )
            result = handoffs.CreateResult(urgent.created, urgent.handoff, urgent.desk)
        else:
            result = handoffs.create_handoff(
                state.engine,
                patient.account_id,
                state.clock.now(),
                branch_id=body.branch_id,
                reason_code=body.reason_code,
                source_agent=body.source_agent,
                summary=body.summary,
                priority=body.priority,
            )
    except handoffs.VerificationRequired:
        raise _verification_required(request, body.branch_id) from None
    except handoffs.BranchRequired:
        raise _error(422, "branch_required", "Which branch should we contact?") from None
    except handoffs.BranchNotFound:
        raise _error(404, "branch_not_found", "No such branch.") from None
    if not result.created:
        response.status_code = 200  # the open ticket was updated, not duplicated
    return {"created": result.created, "handoff": result.handoff, "desk": result.desk}


@router.post("/urgent", status_code=201)
def urgent_message(
    body: UrgentBody, patient: Patient, request: Request, response: Response
) -> dict:
    """The urgent pre-screen's host call for a verified patient's urgent message (D20, D52). It is
    in no agent's tool list. An anonymous session gets no ticket and so is refused here; its card
    comes from the pre-screen."""
    state = request.app.state
    try:
        result = handoffs.escalate_urgent(
            state.engine,
            state.sms,
            state.metrics,
            patient.account_id,
            state.clock.now(),
            branch_id=body.branch_id,
            message=body.message,
        )
    except handoffs.VerificationRequired:
        raise _error(
            401, "verification_required", "Please verify your phone number first."
        ) from None
    except handoffs.BranchRequired:
        raise _error(422, "branch_required", "Which branch should we contact?") from None
    except handoffs.BranchNotFound:
        raise _error(404, "branch_not_found", "No such branch.") from None
    if not result.created:
        response.status_code = 200
    return {
        "created": result.created,
        "escalated": result.escalated,
        "handoff": result.handoff,
        "desk": result.desk,
        "emergency": result.emergency,
    }


@router.get("/current")
def current_handoff(patient: Patient, request: Request) -> dict:
    state = request.app.state
    return handoffs.current_handoff(
        state.engine, state.settings, patient.account_id, state.clock.now()
    )


@router.post("/current/never-mind")
def never_mind(patient: Patient, request: Request) -> dict:
    state = request.app.state
    try:
        handoffs.never_mind(state.engine, patient.account_id, state.clock.now())
    except handoffs.NoOpenHandoff:
        raise _no_open_handoff() from None
    return {"status": "closed", "assistant_active": True}


@router.get("/current/messages")
def messages(patient: Patient, request: Request) -> dict:
    return {"messages": handoffs.patient_messages(request.app.state.engine, patient.account_id)}


@router.post("/current/messages", status_code=201)
def post_message(body: MessageBody, patient: Patient, request: Request) -> dict:
    state = request.app.state
    try:
        return handoffs.post_patient_message(
            state.engine, patient.account_id, state.clock.now(), body.body
        )
    except handoffs.NoOpenHandoff:
        raise _no_open_handoff() from None


def _no_open_handoff() -> HTTPException:
    return _error(404, "no_open_handoff", "There is no open request with the clinic.")


@staff_router.get("")
def staff_inbox(staff: Staff, request: Request) -> dict:
    return {"handoffs": handoffs.staff_inbox(request.app.state.engine, staff.branch_id)}


@staff_router.get("/{handoff_id}")
def staff_ticket(handoff_id: int, staff: Staff, request: Request) -> dict:
    state = request.app.state
    try:
        return handoffs.staff_view_ticket(
            state.engine,
            staff_user_id=staff.user_id,
            staff_branch_id=staff.branch_id,
            handoff_id=handoff_id,
            now=state.clock.now(),
        )
    except handoffs.HandoffNotFound:
        raise _error(404, "not_found", "No such request.") from None


@staff_router.post("/{handoff_id}/reply", status_code=201)
def staff_reply(handoff_id: int, body: MessageBody, staff: Staff, request: Request) -> dict:
    state = request.app.state
    try:
        return handoffs.staff_reply(
            state.engine,
            state.settings,
            state.sms,
            state.metrics,
            staff_user_id=staff.user_id,
            staff_branch_id=staff.branch_id,
            handoff_id=handoff_id,
            now=state.clock.now(),
            body=body.body,
        )
    except handoffs.HandoffNotFound:
        # Another branch's ticket looks the same as a ticket that does not exist.
        raise _error(404, "not_found", "No such request.") from None
    except handoffs.HandoffClosed:
        raise _error(409, "handoff_closed", "This request is already closed.") from None


@staff_router.post("/{handoff_id}/acknowledge")
def acknowledge_urgent(handoff_id: int, staff: Staff, request: Request) -> dict:
    state = request.app.state
    try:
        ticket = handoffs.acknowledge_urgent(
            state.engine,
            staff_user_id=staff.user_id,
            staff_branch_id=staff.branch_id,
            handoff_id=handoff_id,
            now=state.clock.now(),
        )
    except handoffs.HandoffNotFound:
        raise _error(404, "not_found", "No such request.") from None
    except handoffs.HandoffClosed:
        raise _error(409, "handoff_closed", "This request is already closed.") from None
    except handoffs.NotUrgent:
        raise _error(409, "not_urgent", "This request is not marked urgent.") from None
    return {"handoff": ticket}
