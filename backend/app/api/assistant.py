"""``POST /assistant/turn``: the assistant over HTTP (issue #109, docs/chat.md).

Every message goes through the urgent pre-screen first. A booking or change is staged only; the
patient confirms with the button endpoints, never with typed text. Identity comes from the server
session, so a session sees only its own patient's data and an anonymous one stays at the
orchestrator and FAQ until OTP. Nothing in a log line, audit row or URL carries message text.
"""

import json
import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app import conversations
from app.anonymous_caps import TOKEN_HEADER, new_session_token, valid_session_id
from app.audit import write_audit
from app.auth.client_ip import client_ip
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
    """An anonymous session when no token is sent; 401 ``session_expired`` for a dead one.

    An anonymous visitor keeps one id across messages by sending back the signed token the server
    issued (``X-Anonymous-Session``); a missing or forged one gets a fresh id, and the IP and
    daily caps still bind it (D49). ``anonymous_token`` is set only when a new one was issued.
    """
    from assistant.runtime import Session

    token = _bearer_token(request)
    if token is None:
        secret = request.app.state.settings.auth_secret
        known = valid_session_id(secret, request.headers.get(TOKEN_HEADER))
        issued = None
        if known is None:
            issued = new_session_token(secret)
            known = valid_session_id(secret, issued)
        session = Session(session_id=f"anon-{known}", authenticated=False, account_id="")
        request.state.anonymous_token = issued
        return session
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


def _capped_reply(engine, branch_id: int, verdict: str) -> str:
    """Server-authored, so no model is asked: branch phone, 112/108, and for the session cap an
    OTP offer (D41, D48, D49)."""
    from assistant.prescreen.guidance import unscreened_reminder

    with engine.connect() as conn:
        phone = conn.execute(
            text("SELECT phone FROM branches WHERE id = :id"), {"id": branch_id}
        ).scalar()
    call = f"the branch on {phone}" if phone else "the branch"
    if verdict == "ip":
        lead = f"Too many requests from this network, try again later or call {call}."
    elif verdict == "daily":
        lead = f"The assistant is very busy today. Please call {call}."
    else:
        lead = (
            "You have reached the limit for chatting without verifying. "
            f"Please call {call}, or verify your phone number with a one-time code to continue."
        )
    return f"{lead}\n\n{unscreened_reminder(_branch_contacts(engine), str(branch_id))}"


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


def _events(result, turn, sent_branch: int) -> list[dict[str, Any]]:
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
        elif kind in ("handoff_status", "resume", "handoff_offer", "service", "policy"):
            events.append({"type": "ui", "component": item})
    if turn is not None and not result.urgent:
        if any(r.reason == "unauthenticated" for r in turn.rejections):
            events.append({"type": "otp_required"})
    if turn is not None and turn.branch_id is not None and int(turn.branch_id) != sent_branch:
        events.append({"type": "branch", "branch_id": int(turn.branch_id)})
    return events


def _respond(request: Request, events: list[dict[str, Any]]) -> Response:
    issued = getattr(request.state, "anonymous_token", None)
    if issued:
        events = [*events, {"type": "anon_session", "token": issued}]
    return Response(
        "".join(_line(e) for e in [*events, {"type": "done"}]), media_type="application/x-ndjson"
    )


def _anonymous_cap(request: Request, state, body: TurnRequest, session) -> Response | None:
    """Over a cap, answer from the server with no model call (D49). The urgent keyword stage
    runs first and is never counted or blocked: a keyword hit takes the normal path."""
    from assistant.executor import session_hash
    from assistant.prescreen.keywords import keyword_hit

    if keyword_hit(body.message) is not None:
        return None
    caps = state.anonymous_caps
    ip = client_ip(request, state.settings.trusted_proxy_hops)
    verdict = caps.check(session_id=session.session_id, ip=ip, now=state.clock.now())
    if verdict == "ok":
        return None
    state.monitor.record_turn(
        session_hash=session_hash(session.session_id),
        result=None,
        status="ok",
        urgent=False,
        authenticated=False,
    )
    state.monitor.metrics.inc(f"assistant_anonymous_capped_{verdict}")
    log.info("assistant_turn capped=%s authenticated=False", verdict)  # no text, no IP
    events: list[dict[str, Any]] = [
        {"type": "text", "delta": _capped_reply(state.engine, body.branch_id, verdict)}
    ]
    if verdict == "session":
        events.append({"type": "otp_required"})
    return _respond(request, events)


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
    if not session.authenticated:
        capped = _anonymous_cap(request, state, body, session)
        if capped is not None:
            return capped
    if not session.authenticated:
        # An anonymous session keeps no server state, so the one-time English-only note lives
        # in the same disposable cache as the caps.
        session.task_state.language_note_shown = state.anonymous_caps.language_note_seen(
            session.session_id
        )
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

    def unavailable(reason: str, ran: TurnResult | None = None):
        """The assistant cannot answer: the clinic phone and an offer of a handoff (NFR-22).

        ``ran`` is a turn the orchestrator already ran: its model calls stay in telemetry.
        """
        holder["failed"] = (
            reason == "rollout_unavailable"
        )  # a switch set on purpose is not a failure
        holder["status"] = reason
        branch_id = int(ran.branch_id) if ran and ran.branch_id else body.branch_id
        offer = {"type": "handoff_offer", "branch_id": branch_id, "reason_code": "agent_error"}
        holder["turn"] = TurnResult(
            reply=_unavailable_message(state.engine, branch_id),
            route="reply",
            ui=[offer],
            pending_action=None,
            handoff=None,
            rejections=ran.rejections if ran else [],
            calls=ran.calls if ran else [],
            delegations=ran.delegations if ran else 0,
            versions=ran.versions if ran else {},
            tool_errors=ran.tool_errors if ran else [],
            tool_calls=ran.tool_calls if ran else {},
            branch_id=ran.branch_id if ran else None,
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
                    disabled_agents=frozenset({"reschedule", "cancellation"}),
                    rollout=state.rollout,
                ),
                selected_branch=str(body.branch_id),  # the Branch box above the chat
            )
            if holder["turn"].unavailable_agent:
                return unavailable("agent_disabled", ran=holder["turn"])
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
    if turn is not None and not session.authenticated and session.task_state.language_note_shown:
        state.anonymous_caps.mark_language_note(session.session_id)
    for item in turn.ui if turn is not None else []:
        if item.get("type") == "handoff_offer":
            item.setdefault("branch_id", int(turn.branch_id or body.branch_id))
    monitor.record_turn(
        session_hash=session_hash(session.session_id),
        result=turn,
        status=holder.get("status", "model_failed") if holder.get("failed") else "ok",
        urgent=result.urgent,
        authenticated=session.authenticated,
    )
    goal, handoff_kind = conversations.turn_outcome(turn, urgent=result.urgent)
    # Anonymous sessions are counted only when they got an FAQ answer; each answer adds one to the
    # session's faq_answers, so a visitor reusing one session token is still counted per answer.
    if session.authenticated or goal == "faq":
        conversations.record(
            state.engine,
            session_hash=session_hash(session.session_id),
            branch_id=body.branch_id,
            verified=session.authenticated,
            now=state.clock.now(),
            goal=goal,
            handoff_kind=handoff_kind,
            faq_answers=1 if goal == "faq" else 0,
        )
    # Metadata only: never the message, a name or a phone.
    log.info(
        "assistant_turn route=%s urgent=%s authenticated=%s",
        turn.route if turn else "urgent",
        result.urgent,
        session.authenticated,
    )
    events = _events(result, turn, body.branch_id)
    return _respond(request, events)
