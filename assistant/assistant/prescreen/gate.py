"""The pre-screen in front of the orchestrator (plan 9.1 step 1).

``screened_turn`` is the only way a message reaches the orchestrator. It runs the pre-screen
first, for every message, whoever sent it. An urgent message gets the emergency card and the
orchestrator is never called; with a ``backend`` the urgent flow runs too (``urgent.py``). An
unscreened message gets guidance and routing continues.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..privacy import Redactor
from ..runtime import Session, TurnResult
from ..urgent import run_urgent_flow
from .screen import PreScreen, PrescreenResult


@dataclass(frozen=True)
class ScreenedTurn:
    reply: str
    urgent: bool
    prescreen: PrescreenResult
    turn: TurnResult | None  # None when the orchestrator was not asked
    ui: list[dict[str, Any]] = field(default_factory=list)  # server components (status, resume)


def screened_turn(
    prescreen: PreScreen,
    *,
    session: Session,
    message: str,
    orchestrate: Callable[[], TurnResult],
    branch_id: str | None = None,
    backend: Any = None,
) -> ScreenedTurn:
    # Stage 2 sends the text to a model, so names and phones go first (plan 8.5 gate 19, D28).
    terms = backend.private_terms(session) if backend is not None else []
    result = prescreen.screen(
        Redactor(terms).text(message), session_id=session.session_id, branch_id=branch_id
    )
    if result.urgent:
        notice = result.notice or ""
        if backend is None:  # the card alone; the caller runs the urgent flow itself
            return ScreenedTurn(reply=notice, urgent=True, prescreen=result, turn=None)
        flow = run_urgent_flow(
            backend,
            session,
            notice=notice,
            stage=result.stage or "keyword",
            message=message,
            branch_id=branch_id,
        )
        return ScreenedTurn(flow.reply, True, result, None, flow.ui)
    turn = orchestrate()
    if result.card == "full":  # the guidance leads, then the normal reply
        reply = f"{result.notice}\n\n{turn.reply}"
    elif result.card == "reminder":  # one line, after the reply
        reply = f"{turn.reply}\n\n{result.notice}"
    else:
        reply = turn.reply
    return ScreenedTurn(reply=reply, urgent=False, prescreen=result, turn=turn, ui=turn.ui)
