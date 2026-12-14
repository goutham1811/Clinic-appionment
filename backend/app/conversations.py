"""Conversation outcomes for the containment rate (plan 9.8, D37; issue #52).

One row per patient session. A turn can add a goal (a completed FAQ answer) or a handoff kind;
the confirm endpoints add the booking, reschedule or cancellation goal. The first goal and the
first handoff kind stick; ``faq_answers`` adds up every completed FAQ answer. Rows hold no
identity and no message text.
"""

import logging
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, text

log = logging.getLogger(__name__)

GOALS = ("booking", "reschedule", "cancellation", "faq")
HANDOFF_KINDS = ("urgent", "patient_requested", "other")


def turn_outcome(turn: Any | None, *, urgent: bool) -> tuple[str | None, str | None]:
    """(goal, handoff_kind) for one turn. Confirm-button goals are recorded by their endpoints."""
    if urgent:
        return None, "urgent"
    if turn is None:
        return None, None
    if turn.handoff:
        reason = str(turn.handoff.get("reason_code", ""))
        return None, "patient_requested" if reason == "patient_request" else (
            "urgent" if reason == "urgent" else "other"
        )
    if turn.route == "faq" and ("faq", "done") in turn.outcomes:
        return "faq", None
    return None, None


def record(
    engine: Engine,
    *,
    session_hash: str,
    branch_id: int,
    verified: bool,
    now: datetime,
    goal: str | None = None,
    handoff_kind: str | None = None,
    faq_answers: int = 0,
) -> None:
    """Upsert the session's row. Never raises: a report gap must not fail a patient's request."""
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO conversation_outcomes "
                    "(session_hash, branch_id, started_at, verified, goal, handoff_kind, "
                    "faq_answers) "
                    "VALUES (:h, :b, :t, :v, :g, :k, :f) "
                    "ON CONFLICT (session_hash) DO UPDATE SET "
                    "goal = COALESCE(conversation_outcomes.goal, EXCLUDED.goal), "
                    "handoff_kind = COALESCE(conversation_outcomes.handoff_kind, "
                    "EXCLUDED.handoff_kind), "
                    "faq_answers = conversation_outcomes.faq_answers + EXCLUDED.faq_answers"
                ),
                {
                    "h": session_hash,
                    "b": branch_id,
                    "t": now,
                    "v": verified,
                    "g": goal,
                    "k": handoff_kind,
                    "f": faq_answers,
                },
            )
    except Exception as exc:
        log.error("conversation_outcome_failed error=%s", type(exc).__name__)


def record_goal(
    engine: Engine, session_id: int | str, branch_id: int, goal: str, now: datetime
) -> None:
    """A confirmed booking, reschedule or cancellation: only patients with a session reach this."""
    from assistant.executor import session_hash

    record(
        engine,
        session_hash=session_hash(str(session_id)),
        branch_id=branch_id,
        verified=True,
        now=now,
        goal=goal,
    )
