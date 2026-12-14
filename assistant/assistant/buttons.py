"""The button path (plan 9.1): the host calls the backend directly, no agent is involved.

Confirm and "Hold again" are in no agent's tool list. Only a button press reaches them, so chat
text such as "yes, confirm it" can never change an appointment. The reply text is server-authored
and shows the doctor, date and time only (no profile name, no health detail). Each press also
updates the server-held task state so the next message continues cleanly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .stub_backend import BackendError

if TYPE_CHECKING:
    from .runtime import Session


@dataclass
class ButtonResult:
    status: str  # confirmed, expired, held, slot_taken, unknown_hold, pending_action_exists
    message: str
    actions: list[str] = field(default_factory=list)
    ui: list[dict[str, Any]] = field(default_factory=list)


def press_confirm(backend: Any, session: Session, hold_id: str) -> ButtonResult:
    state = session.task_state
    try:
        outcome = backend.confirm_booking(session, hold_id)
    except BackendError as refusal:
        return ButtonResult(refusal.code, "That hold is no longer available.")
    state.hold_id = None
    state.last_question = None
    if outcome["status"] == "expired":
        # The booking flow stays in place so "Hold again" (or a new request) continues cleanly.
        return ButtonResult("expired", outcome["message"], outcome["actions"])
    state.active_agent = None
    state.offered_slots = []
    message = (
        f"Your appointment with {outcome['doctor_name']} on {outcome['local_label']} is booked."
    )
    return ButtonResult("confirmed", message)


def press_confirm_request(backend: Any, session: Session, request_id: str) -> ButtonResult:
    """Confirm a staged cancel or reschedule. Host-only, like booking Confirm."""
    state = session.task_state
    try:
        outcome = backend.confirm_request(session, request_id)
    except BackendError as refusal:
        return ButtonResult(refusal.code, "That request is no longer available.")
    state.last_question = None
    if outcome["status"] != "confirmed":
        return ButtonResult(outcome["status"], outcome["message"])
    state.active_agent = None
    state.offered_slots = []
    if outcome["kind"] == "cancellation":
        message = (
            f"Your appointment with {outcome['doctor_name']} on {outcome['old_local_label']} "
            "is cancelled. There is no charge."
        )
    else:
        message = (
            f"Your appointment with {outcome['doctor_name']} is moved to "
            f"{outcome['local_label']}. The earlier time on {outcome['old_local_label']} "
            "is released."
        )
    return ButtonResult("confirmed", message)


def press_hold_again(backend: Any, session: Session, hold_id: str) -> ButtonResult:
    try:
        outcome = backend.hold_again(session, hold_id)
    except BackendError as refusal:
        return ButtonResult(refusal.code, "I could not hold that time again.")
    if outcome["status"] != "held":
        return ButtonResult(outcome["status"], outcome["message"])
    described = backend.describe_hold(session, outcome["hold_id"])
    session.task_state.hold_id = outcome["hold_id"]
    card = {"type": "appointment", "actions": ["confirm", "discard"], **described}
    return ButtonResult("held", "I have held that time again. Press Confirm to book it.", ui=[card])


def press_resume_booking(backend: Any, session: Session, resume_token: str) -> ButtonResult:
    """The urgent flow's "Resume booking" (D51): a fresh hold if the same time is still free.
    Never automatic, and chat text cannot reach it. A staged reschedule or cancellation comes
    back as a fresh staged request for the patient to confirm."""
    try:
        outcome = backend.resume_after_urgent(session, resume_token)
    except BackendError as refusal:
        return ButtonResult(refusal.code, "I could not resume that.")
    if outcome["status"] in ("expired", "slot_taken", "appointment_changed"):
        return ButtonResult(outcome["status"], outcome["message"], outcome.get("actions", []))
    if outcome["status"] == "held":
        described = backend.describe_hold(session, outcome["hold_id"])
        session.task_state.hold_id = outcome["hold_id"]
        card = {"type": "appointment", "actions": ["confirm", "discard"], **described}
        return ButtonResult(
            "held", "I have held that time again. Press Confirm to book it.", ui=[card]
        )
    described = backend.describe_request(session, outcome["request_id"])
    card = {"type": "appointment", "actions": ["confirm", "discard"], **(described or {})}
    return ButtonResult(
        "staged", "Your request is ready again. Press Confirm to apply it.", ui=[card]
    )


def press_never_mind(backend: Any, session: Session) -> ButtonResult:
    """The patient closes their own ticket and the assistant resumes (plan 8.6)."""
    if not backend.never_mind(session):
        return ButtonResult("no_open_handoff", "There is no open request to close.")
    return ButtonResult("closed", "Okay, I have closed your request to the branch team.")
