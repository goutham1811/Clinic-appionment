"""The pre-screen in front of the orchestrator (plan 9.1 step 1).

``screened_turn`` is the only way a message reaches the orchestrator. It runs the pre-screen
first, for every message, whoever sent it. An urgent message gets the emergency card and the
orchestrator is never called. An unscreened message gets guidance and routing continues.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ..runtime import Session, TurnResult
from .screen import PreScreen, PrescreenResult


@dataclass(frozen=True)
class ScreenedTurn:
    reply: str
    urgent: bool
    prescreen: PrescreenResult
    turn: TurnResult | None  # None when the orchestrator was not asked


def screened_turn(
    prescreen: PreScreen,
    *,
    session: Session,
    message: str,
    orchestrate: Callable[[], TurnResult],
    branch_id: str | None = None,
) -> ScreenedTurn:
    result = prescreen.screen(message, session_id=session.session_id, branch_id=branch_id)
    if result.urgent:
        return ScreenedTurn(reply=result.notice or "", urgent=True, prescreen=result, turn=None)
    turn = orchestrate()
    if result.card == "full":  # the guidance leads, then the normal reply
        reply = f"{result.notice}\n\n{turn.reply}"
    elif result.card == "reminder":  # one line, after the reply
        reply = f"{turn.reply}\n\n{result.notice}"
    else:
        reply = turn.reply
    return ScreenedTurn(reply=reply, urgent=False, prescreen=result, turn=turn)
