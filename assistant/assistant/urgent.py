"""The urgent flow after the pre-screen says urgent (plan 8.6, D43, D44, D51 to D53).

Everything here is server-side and none of it is an agent tool. The patient gets the emergency
guidance at once; a verified patient also gets one priority ticket (raised in place when one is
open) and has any hold or staged request released, with a "Resume booking" button for the
staged request. An anonymous patient gets the guidance and a content-free counter row, never a
ticket and never an OTP offer. The orchestrator is not asked, so the assistant cannot offer to
carry on booking.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .runtime import Session

HOLD_RELEASED_LINE = "Your held time has been released."
RESUME_LINE = " If this was a mistake, you can press Resume booking within 10 minutes."


@dataclass
class UrgentOutcome:
    reply: str
    ui: list[dict[str, Any]] = field(default_factory=list)
    handoff: dict[str, Any] | None = None
    released: dict[str, Any] | None = None


def run_urgent_flow(
    backend: Any,
    session: Session,
    *,
    notice: str,
    stage: str,
    message: str,
    branch_id: str | None,
) -> UrgentOutcome:
    """``notice`` is the pre-screen's server-authored card: it leads the reply every time."""
    if not session.authenticated:
        backend.count_anonymous_urgent(branch_id, stage)
        return UrgentOutcome(reply=notice)
    outcome = backend.escalate_urgent(session, message, branch_id)
    ui: list[dict[str, Any]] = [{"type": "handoff_status", **_status(outcome)}]
    reply, released_ui, released = release_for_resume(backend, session, notice)
    return UrgentOutcome(reply, ui + released_ui, outcome, released)


def release_for_resume(
    backend: Any, session: Session, notice: str
) -> tuple[str, list[dict[str, Any]], dict[str, Any] | None]:
    """Release the verified patient's hold or staged request and reset the task state. Returns
    the reply (the notice, plus the released lines) and the Resume button, if any."""
    released = backend.release_for_urgent(session)
    state = session.task_state
    state.hold_id = None
    state.active_agent = None
    state.offered_slots = []
    state.last_question = None
    state.consecutive_errors = 0
    if not released:
        return notice, [], None
    ui = [
        {
            "type": "resume",
            "actions": ["resume_booking"],
            "resume_token": released["resume_token"],
            "resume_until": released["resume_until"].isoformat(),
        }
    ]
    return f"{notice}\n\n{HOLD_RELEASED_LINE}{RESUME_LINE}", ui, released


def _status(outcome: dict[str, Any]) -> dict[str, Any]:
    desk = outcome["desk"]
    return {
        "handoff_id": outcome["handoff_id"],
        "priority": outcome["priority"],
        "message": desk["message"],
        "branch_phone": desk["branch_phone"],
    }
