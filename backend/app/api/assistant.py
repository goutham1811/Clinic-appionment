"""``POST /assistant/turn``: the assistant over HTTP (issue #109, docs/chat.md).

Every message goes through the urgent pre-screen first. A booking or change is staged only; the
patient confirms with the button endpoints, never with typed text. Identity comes from the server
session, so a session sees only its own patient's data and an anonymous one stays at the
orchestrator and FAQ until OTP. Nothing in a log line, audit row or URL carries message text.
"""

import json
import logging
import secrets
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app import conversations
from app.audit import write_audit
from app.auth.deps import _bearer_token
from app.auth.sessions import SessionExpired, Unauthenticated, resolve_session
from app.monitoring import ROLLOUT_STATE_UNREADABLE

log = logging.getLogger("app.assistant")
router = APIRouter(tags=["assistant"])

MAX_MESSAGE_CHARS = 2000


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")  # no patient or profile field is ever accepted

    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    branch_id: int


def _line(event: dict[str, Any]) -> str:
    return json.dumps(event, ensure_ascii=False) + "\n"


MAX_SESSION_STATES = 1000  # signed-in sessions kept in memory; the least recently used go first


def _session_for(request: Request):
    """An anonymous session when no token is sent; 401 ``session_expired`` for a dead one."""
    from assistant.runtime import Session

    token = _bearer_token(request)
    if token is None:
        return Session(
            session_id=f"anon-{secrets.token_hex(8)}", authenticated=False, account_id=""
        )
    try:
        found = resolve_session(request.app.state.engine, token, request.app.state.clock.now())
    except (SessionExpired, Unauthenticated):
        raise HTTPException(
            status_code=401,
            detail={
                "code": "session_expired",
                "message": "Your session has ended. Please verify again.",
            },
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    states = request.app.state.assistant_sessions
    session = states.get(found.session_id)
    if session is not None:
        states.move_to_end(found.session_id)
    else:
        session = Session(
            session_id=str(found.session_id), authenticated=True, account_id=str(found.account_id)
        )
        states[found.session_id] = session
        while len(states) > MAX_SESSION_STATES:
            states.popitem(last=False)
    return session


def _branch_contacts(engine):
    from assistant.prescreen import BranchContact

    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT id, name, emergency_contact FROM branches ORDER BY id")
        ).all()
    return [BranchContact(str(r.id), r.name, r.emergency_contact) for r in rows]


def _unavailable_message(engine, branch_id: int) -> str:
    """What the chat shows when the assistant cannot answer: the branch phone, never a dead end."""
    with engine.connect() as conn:
        phone = conn.execute(
            text("SELECT phone FROM branches WHERE id = :id"), {"id": branch_id}
        ).scalar()
    call = f"Please call the clinic on {phone}." if phone else "Please call the clinic."
    return (
        f"The assistant is not available right now. {call} "
        "An appointment already held for you can still be confirmed with its button."
    )


def _note_rollout_unreadable(state, reason: str) -> None:
    """Alert and audit that the shared rollout state could not be read. Never fails the turn:
    a failure here is logged with the exception type only (issue #113, NFR-24)."""
    try:
        if state.monitor.alert(ROLLOUT_STATE_UNREADABLE):  # the cooldown keeps this to one row
            with state.engine.begin() as conn:
                write_audit(
                    conn,
                    actor="system",
                    action="rollout.state_unreadable",
                    entity="agent_rollout",
                    entity_id=None,
                    at=state.clock.now(),
                    after={"reason": reason},
                )
    except Exception as exc:
        log.error("rollout_unreadable_note_failed error=%s", type(exc).__name__)


def _card(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "appointment",
        "kind": item.get("kind", "hold"),
        "id": str(item.get("hold_id") or item["request_id"]),
        "doctor_name": item["doctor_name"],
        "label": item["local_label"],
        "profile_label": item["profile_label"],
        "patient_name": item.get("profile_name"),  # joined for the card only; never the model
        "actions": item["actions"],
    }


def _events(result, turn) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    notice = result.prescreen.notice
    reply = result.reply
    if notice:
        events.append({"type": "emergency", "text": notice})
        reply = reply.replace(notice, "", 1).strip()
    if reply:
        events.append({"type": "text", "delta": reply})
    for item in result.ui:
        kind = item.get("type")
        if kind == "slots":
            chips = [s["local_label"] for s in item["slots"]]
            events.append({"type": "chips", "items": chips})
        elif kind == "appointment":
            events.append({"type": "ui", "component": _card(item)})
        elif kind in ("handoff_status", "resume", "handoff_offer"):
            events.append({"type": "ui", "component": item})
    if turn is not None and not result.urgent:
        if any(r.reason == "unauthenticated" for r in turn.rejections):
            events.append({"type": "otp_required"})
    return events


@router.post("/assistant/turn")
def assistant_turn(body: TurnRequest, request: Request) -> Response:
    state = request.app.state
    model = getattr(state, "assistant_model", None)
    classifier = getattr(state, "assistant_classifier", None)
    if model is None or classifier is None:
        raise HTTPException(
            status_code=503,
            detail={
                "code": "assistant_unavailable",
                "message": _unavailable_message(state.engine, body.branch_id),
            },
        )
    from assistant.allowlists import ORCHESTRATOR
    from assistant.executor import session_hash
    from assistant.model import ModelCallFailed
    from assistant.prescreen import PreScreen, screened_turn
    from assistant.rollout import RolloutUnavailable
    from assistant.runtime import Config, TurnResult, run_turn

    session = _session_for(request)
    monitor = state.monitor
    prescreen = PreScreen(
        classifier,
        state.clock,
        _branch_contacts(state.engine),
        alerts=monitor,
        storage=state.prescreen_storage,
    )
    backend = state.assistant_backend
    backend.set_turn_branch(session, body.branch_id)
    holder: dict[str, Any] = {}

    def unavailable(reason: str):
        """The assistant cannot answer: the clinic phone and an offer of a handoff (NFR-22)."""
        holder["failed"] = (
            reason == "rollout_unavailable"
        )  # a switch set on purpose is not a failure
        holder["status"] = reason
        offer = {"type": "handoff_offer", "branch_id": body.branch_id, "reason_code": "agent_error"}
        holder["turn"] = TurnResult(
            reply=_unavailable_message(state.engine, body.branch_id),
            route="reply",
            ui=[offer],
            pending_action=None,
            handoff=None,
            rejections=[],
            calls=[],
            delegations=0,
        )
        return holder["turn"]

    def orchestrate():
        try:
            # Read the shared state first: unreadable means unavailable, never a guess.
            if ORCHESTRATOR in state.rollout.disabled:
                return unavailable("agent_disabled")
            holder["turn"] = run_turn(
                model=model,
                backend=backend,
                session=session,
                message=body.message,
                config=Config(
                    disabled_agents=frozenset({"reschedule", "cancellation", "faq"}),
                    rollout=state.rollout,
                ),
            )
            if holder["turn"].unavailable_agent:
                return unavailable("agent_disabled")
        except RolloutUnavailable as exc:
            _note_rollout_unreadable(state, str(exc))
            return unavailable("rollout_unavailable")
        except ModelCallFailed:
            # The model is down (NFR-11): the chat shows the clinic phone, and the staged hold's
            # Confirm button still works because it never goes through the model.
            holder["failed"] = True
            return TurnResult(
                reply=_unavailable_message(state.engine, body.branch_id),
                route="reply",
                ui=[],
                pending_action=None,
                handoff=None,
                rejections=[],
                calls=[],
                delegations=0,
            )
        return holder["turn"]

    try:
        result = screened_turn(
            prescreen,
            session=session,
            message=body.message,
            orchestrate=orchestrate,
            branch_id=str(body.branch_id),
            backend=backend,
        )
    finally:
        backend.end_turn(session)
    turn = holder.get("turn")
    monitor.record_turn(
        session_hash=session_hash(session.session_id),
        result=turn,
        status=holder.get("status", "model_failed") if holder.get("failed") else "ok",
        urgent=result.urgent,
        authenticated=session.authenticated,
    )
    goal, handoff_kind = conversations.turn_outcome(turn, urgent=result.urgent)
    # Anonymous sessions are counted only when they got an FAQ answer (anonymous FAQ line).
    if session.authenticated or goal == "faq":
        conversations.record(
            state.engine,
            session_hash=session_hash(session.session_id),
            branch_id=body.branch_id,
            verified=session.authenticated,
            now=state.clock.now(),
            goal=goal,
            handoff_kind=handoff_kind,
        )
    # Metadata only: never the message, a name or a phone.
    log.info(
        "assistant_turn route=%s urgent=%s authenticated=%s",
        turn.route if turn else "urgent",
        result.urgent,
        session.authenticated,
    )
    events = _events(result, turn) + [{"type": "done"}]
    return Response("".join(_line(e) for e in events), media_type="application/x-ndjson")
