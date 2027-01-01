"""The assistant turn: orchestrator, delegation, the shared specialist runner.

``run_turn`` is the seam the tests and the spike drive. It never touches a database: every
tool call goes through ``ToolExecutor``. Task state is held on the server and derived from
what the executor saw, not from what a model says.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from .allowlists import ALLOWLISTS, BOOKING, ORCHESTRATOR
from .delegation import (
    AgentResult,
    Brief,
    PendingAction,
    error_result,
    fence,
    parse_submitted,
)
from .executor import Rejection, RunSink, ToolExecutor
from .language import ENGLISH_ONLY_NOTE, LANGUAGE_FALLBACK, LANGUAGE_FALLBACK_PHONE, is_non_english
from .memory import remember, safe_preferences
from .model import Model, ModelCallFailed, ModelReply, ModelRequest, RunLimitReached, Usage
from .privacy import Redactor, redact_request
from .prompts import (
    BOOKING_PROMPT,
    CANCELLATION_PROMPT,
    FAQ_PROMPT,
    ORCHESTRATOR_PROMPT,
    RESCHEDULE_PROMPT,
)
from .rollout import AgentVersion, Rollout
from .stub_backend import BRANCH_TZ, local_label
from .stub_handoffs import REASON_CODES
from .tools import SUBMIT_RESULT, tools_for, tools_from
from .urgent import release_for_resume

SPECIALISTS = ("booking", "reschedule", "cancellation", "faq")
WRITE_SPECIALISTS = frozenset({"booking", "reschedule", "cancellation"})
PENDING_REPLY = (
    "That time is held for you, but it is not booked yet. "
    "Check the details and press Confirm to book it."
)
_NEGATED = re.compile(
    r"\b(?:not|never|\w+n't)\s+(?:(?:yet|been|successfully)\s+)*"
    r"(?:held|reserved|booked|confirmed|scheduled)\b",
    re.I,
)
_CLAIM = re.compile(r"\b(?:booked|confirmed|scheduled)\b|\ball set\b", re.I)
PENDING_REPLIES = {
    "cancellation": (
        "That appointment is not cancelled yet. Check the details and press Confirm to cancel it."
    ),
    "reschedule": (
        "That appointment is not moved yet. Check the new time and press Confirm to move it."
    ),
}
_CHANGE_NEGATED = re.compile(
    r"\b(?:not|never|\w+n't)\s+(?:yet\s+)?(?:been\s+)?(?:cancell?ed|rescheduled|moved|changed)\b",
    re.I,
)
_CHANGE_CLAIM = re.compile(r"\b(?:cancell?ed|rescheduled|moved|changed)\b|\ball set\b", re.I)
# With nothing pending, "held" or "I booked it" is never true: only a hold holds a time, and only
# the Confirm button books one. "It is booked" can be true of an earlier appointment.
NOTHING_HELD_REPLY = (
    "No new time is held or booked for you yet. Choose a time, then press Confirm to book it."
)
_ADVERBS = r"(?:(?:now|already|just|also|successfully|temporarily|all)\s+)*"
# Not a bare "are": "Appointments are scheduled in blocks" is clinic information, not a report.
_BEING = r"(?:\b(?:is|been)|'s|\byou(?:'re| are))\s+" + _ADVERBS
_NEW_HOLD_CLAIM = re.compile(
    rf"\b(?:i|we)(?:'ve| have)?\s+{_ADVERBS}(?:held|reserved|booked)\b"
    rf"|{_BEING}(?:held|reserved)\b",
    re.I,
)
_DONE_CLAIM = re.compile(
    rf"{_BEING}(?:booked|confirmed|scheduled)\b"
    r"(?!\s+by\s+(?:someone|another)|\s+(?:only\s+)?(?:after|when|once)\s+you\b)"
    r"|\b(?:booking|appointment)\s+(?:booked|confirmed)\b|\ball set\b",
    re.I,
)
# Words earlier in the same clause that make it a condition or a denial, not a report.
_NOT_A_REPORT = re.compile(
    r"\b(?:nothing|no|none|neither|nor|once|after|when|if|whether|until|before|unless)\b", re.I
)
_SLOT_TAKEN = re.compile(
    r"\b(?:time|slot)\s+(?:is|has been|was)\s+already\s+(?:booked|held|reserved)\b", re.I
)
# With nothing pending, only an earlier press of Confirm (or the branch) can have cancelled or
# moved an appointment, so "I cancelled it" is never true, and "it is cancelled" needs a record.
NOTHING_CANCELLED_REPLY = (
    "No new cancellation has been made. An appointment is cancelled only when you press Confirm."
)
NOTHING_MOVED_REPLY = (
    "No new change has been made. An appointment is moved only when you press Confirm."
)
_NOT_YET = r"(?!\s+(?:only\s+)?(?:after|when|once)\s+you\b)"
_WAS = r"(?:" + _BEING + r"|\b(?:was|got|has)\s+" + _ADVERBS + r")"
_I_DID = r"\b(?:i|we)(?:'ve| have)?\s+" + _ADVERBS
_MADE = r"(?:confirmed|complete|completed|done|successful)\b"
_UNMADE_CHANGES = {
    "cancellation": (
        re.compile(rf"{_I_DID}cancell?ed\b", re.I),
        re.compile(
            rf"{_WAS}cancell?ed\b{_NOT_YET}"
            rf"|\bcancellation\s+(?:(?:is|has been|was)\s+)?{_MADE}"
            r"|^\s*(?:done\W+)?cancell?ed\s*[.!]",
            re.I,
        ),
    ),
    "reschedule": (
        re.compile(
            rf"{_I_DID}(?:rescheduled\b|(?:moved|changed)\s+(?:it\b|(?:your|the|that)\s+"
            r"(?:appointment|visit|booking|time|slot)\b))",
            re.I,
        ),
        re.compile(
            rf"{_WAS}(?:rescheduled|moved)\b{_NOT_YET}"
            rf"|\b(?:appointment|visit|booking)\s+(?:has been|is|was)\s+{_ADVERBS}changed\b"
            rf"|\b(?:reschedule|rescheduling)\s+(?:(?:is|has been|was)\s+)?{_MADE}"
            r"|^\s*(?:done\W+)?rescheduled\s*[.!]",
            re.I,
        ),
    ),
}
_NOTHING_CHANGED_REPLIES = {
    "cancellation": NOTHING_CANCELLED_REPLY,
    "reschedule": NOTHING_MOVED_REPLY,
}
SPECIALIST_PROMPTS = {
    "booking": BOOKING_PROMPT,
    "reschedule": RESCHEDULE_PROMPT,
    "cancellation": CANCELLATION_PROMPT,
    "faq": FAQ_PROMPT,
}
NEVER_MIND = re.compile(r"^\s*never\s*mind[.!\s]*$", re.I)
HANDOFF_CLOSED_REPLY = "Okay, I have closed your request to the branch team. How can I help?"
FALLBACK_REPLY = (
    "Sorry, I could not finish that. Please try again, or call the branch and we will help."
)
# Server-written when a specialist fails: the model's own wording is never shown.
CHECK_FAILED_REPLY = "I could not check that just now. Please try again in a few minutes."
CHECK_FAILED_HANDED_OFF = (
    "I could not check that just now, so the branch team has been asked to follow up with you."
)
FACTS_DAYS = 14  # the date and weekday list every agent is given


@dataclass(frozen=True)
class Config:
    max_orchestrator_rounds: int = 4
    max_specialist_rounds: int = 8
    max_delegations: int = 3  # plan 4.4: at most 3 delegations per patient message
    max_tokens: int = 1024
    specialist_time_budget_s: float = 30.0  # plan 8.5 gate 9: summed model time per specialist run
    timeouts_are_errors: bool = True  # a timed-out specialist is an error result (gate 9)
    disabled_agents: frozenset[str] = frozenset()  # plan 13: per-agent kill switch
    # Specialists that call the model. All four are live (#44, #46); a test that needs only "a
    # delegation happened" can stub some of them (tests/helpers.py).
    live_agents: frozenset[str] = frozenset({"booking", "reschedule", "cancellation", "faq"})
    memory_enabled: bool = True  # plan 8.7: a per-deployment switch; off means no read, no write
    # Per-agent prompt and allowlist versions, canary and kill switch (plan 13). None: stable v1.
    rollout: Rollout | None = None


@dataclass
class TaskState:
    """Server-held, never the source of truth for a hold (Postgres is). Plan 4.4."""

    active_agent: str | None = None
    entities: dict[str, str] = field(default_factory=dict)
    offered_slots: list[dict[str, str]] = field(default_factory=list)
    hold_id: str | None = None
    last_question: str | None = None
    clarifications: int = 0  # clarifying questions in a row; the third failure is a handoff (8.2)
    consecutive_errors: int = 0  # specialist failures in a row; two means a handoff (plan 8.6)
    language_note_shown: bool = False  # the English-only note is said once (LNG-04)
    # Ids from the last successful lookup (service_id, branch_id), kept across turns so the
    # Booking Agent does not search for them again.
    ids: dict[str, str] = field(default_factory=dict)
    # What the Branch box shows after the last turn. A different value sent later is the
    # patient's own pick, which is newer than any branch named in chat.
    box_branch: str | None = None


@dataclass
class Session:
    """Identity lives here, on the server. No tool argument or brief ever names a patient."""

    session_id: str
    authenticated: bool
    account_id: str = "account-a"
    task_state: TaskState = field(default_factory=TaskState)


@dataclass(frozen=True)
class CallRecord:
    role: str
    latency_s: float
    usage: Usage
    backoff_s: float = 0.0  # time spent waiting to retry; never part of latency_s
    timeouts: int = 0  # timed-out attempts before this reply
    timeout_wait_s: float = 0.0  # time those attempts ran; never part of latency_s


@dataclass
class TurnResult:
    reply: str
    route: str  # booking, reschedule, cancellation, faq, handoff, or reply (no tool call)
    ui: list[dict[str, Any]]
    pending_action: dict[str, str] | None
    handoff: dict[str, Any] | None
    rejections: list[Rejection]
    calls: list[CallRecord]
    delegations: int
    versions: dict[str, str] = field(default_factory=dict)  # agent -> version that ran
    tool_errors: list[tuple[str, str, str]] = field(default_factory=list)  # agent, tool, code
    outcomes: list[tuple[str, str]] = field(default_factory=list)  # specialist, result status
    tool_calls: dict[str, int] = field(default_factory=dict)  # agent -> tool calls attempted
    unavailable_agent: str | None = None  # a delegation reached a disabled specialist
    branch_id: str | None = None  # the branch in effect after the turn

    @property
    def total_tokens(self) -> int:
        return sum(call.usage.total for call in self.calls)

    @property
    def model_latency_s(self) -> float:
        return sum(call.latency_s for call in self.calls)

    @property
    def backoff_s(self) -> float:
        return sum(call.backoff_s for call in self.calls)

    @property
    def timeouts(self) -> int:
        return sum(call.timeouts for call in self.calls)

    @property
    def timeout_wait_s(self) -> float:
        return sum(call.timeout_wait_s for call in self.calls)


# ------------------------------------------------------------------ prompts' context blocks


def fourteen_days(now: datetime) -> list[date]:
    today = now.astimezone(BRANCH_TZ).date()
    return [today + timedelta(days=offset) for offset in range(FACTS_DAYS)]


def resolve_branch(label: Any, branches: list[dict[str, Any]]) -> str | None:
    """The branch id a name or an id means: "Riverside", "Riverside Branch" or "branch-1"."""
    if not label:
        return None
    wanted = str(label).strip().lower()
    for branch in branches:
        name = branch["name"].lower()
        if wanted in (str(branch["branch_id"]).lower(), name, name.removesuffix(" branch")):
            return str(branch["branch_id"])
    return None


# Only words that add nothing to a choice. Anything else in the message leaves "urgent" open.
_CHOICE_LEAD = re.compile(
    r"^(?:(?:i want|i would like|i'd like|i choose|i prefer|at|the)\b\s*)*", re.I
)
_CHOICE_TAIL = re.compile(r"(?:[\s,]*\bplease)?[\s.!]*$", re.I)


def is_branch_choice(message: str, branches: list[dict[str, Any]]) -> bool:
    """The whole message is a branch: "Hillcrest", "I want the Hillcrest Branch please"."""
    choice = _CHOICE_LEAD.sub("", _CHOICE_TAIL.sub("", message.strip()))
    return resolve_branch(choice, branches) is not None


def clinic_facts(
    branches: list[dict[str, Any]], in_effect: str | None, ids: dict[str, str], now: datetime
) -> str:
    """The branch in effect, every branch with its id, the ids kept from earlier turns, and the
    fourteen days from today with their weekdays. Server-authored, given to every agent."""
    listed = "; ".join(f"{b['branch_id']} ({b['name']})" for b in branches)
    effect = next(
        (f"{b['branch_id']} ({b['name']})" for b in branches if str(b["branch_id"]) == in_effect),
        "none",
    )
    known = [
        f"{key}={ids[key]}"
        for key in ("service_id", "branch_id")
        if key in ids and (key != "branch_id" or ids[key] == in_effect)
    ]
    days = "; ".join(f"{day:%Y-%m-%d} {day:%A}" for day in fourteen_days(now))
    return fence(
        "clinic_facts",
        f"branch in effect: {effect}; branches: {listed}; "
        f"known ids: {'; '.join(known) or 'none'}; "
        f"the next {FACTS_DAYS} dates with weekdays: {days}",
    )


def orchestrator_context(session: Session, message: str, now_label: str, facts: str = "") -> str:
    state = session.task_state
    summary = (
        f"active_agent={state.active_agent or 'none'};"
        f" offered_times={len(state.offered_slots)}; hold_pending={bool(state.hold_id)}"
    )
    # The last question was written by a model, so it is data: fenced, never part of the prose.
    waiting = fence("last_question", state.last_question) if state.last_question else ""
    if (
        state.clarifications
    ):  # shown only once a question was asked, so a fresh session is as before
        summary += f"; clarifications_asked={state.clarifications}"
    return (
        f'<session verified="{str(session.authenticated).lower()}"/>\n'
        f"<task_state>{summary}{waiting}</task_state>\n"
        f"<today>{now_label}</today>\n"
        f"{facts + chr(10) if facts else ''}"
        f"{fence('patient_message', message)}"
    )


def specialist_context(
    brief: Brief,
    state: TaskState,
    message: str,
    now_label: str,
    preferences: dict[str, str] | None = None,
    facts: str = "",
) -> str:
    entities = {**state.entities, **brief.entities.model_dump(exclude_none=True)}
    offered = "; ".join(f"{i}. {s['slot_token']} ({s['label']})" for i, s in enumerate(
        state.offered_slots, start=1)) or "none"  # fmt: skip
    return (
        f"<brief agent={brief.agent!r}>{fence('intent', brief.intent)}"
        f"{fence('entities', json.dumps(entities, sort_keys=True))}</brief>\n"
        f"{fence('saved_preferences', json.dumps(preferences or {}, sort_keys=True))}\n"
        f"<task_state>offered_times: {offered}; hold_id: {state.hold_id or 'none'};"
        f" {fence('last_question', state.last_question or 'none')}</task_state>\n"
        f"<today>{now_label}</today>\n"
        f"{facts + chr(10) if facts else ''}"
        f"{fence('patient_message', message)}"
    )


def tool_result_block(tool_use_id: str, content: dict[str, Any] | str) -> dict[str, Any]:
    # Tool results can hold third-party text (a policy, a description): fenced as data (gate 8).
    # A string is already a fenced specialist result.
    text = (
        content
        if isinstance(content, str)
        else fence("tool_result", json.dumps(content, sort_keys=True))
    )
    return {"type": "tool_result", "tool_use_id": tool_use_id, "content": text}


def route_of(reply: ModelReply) -> str:
    """The orchestrator's first decision, read from its first tool call."""
    for use in reply.tool_uses:
        if use.name == "delegate":
            agent = use.input.get("agent")
            return agent if agent in SPECIALISTS else "reply"
        if use.name == "create_handoff":
            return "handoff"
    return "reply"


# ------------------------------------------------------------------------------ the turn


def orchestrator_request(
    messages: list[dict[str, Any]], config: Config, version: AgentVersion | None = None
) -> ModelRequest:
    if version is None:
        return ModelRequest(
            ORCHESTRATOR, ORCHESTRATOR_PROMPT, tools_for(ORCHESTRATOR), messages, config.max_tokens
        )
    return ModelRequest(
        ORCHESTRATOR, version.prompt, tools_from(version.allowlist), messages, config.max_tokens
    )


@dataclass(frozen=True)
class RoutingDecision:
    route: str
    tokens: int
    latency_s: float
    backoff_s: float = 0.0
    timeouts: int = 0
    timeout_wait_s: float = 0.0


def route_message(
    *,
    model: Model,
    session: Session,
    message: str,
    now_label: str,
    config: Config = Config(),  # noqa: B008  (frozen dataclass)
) -> RoutingDecision:
    """The orchestrator's first decision alone, with specialists not run (routing evals)."""
    context = orchestrator_context(session, message, now_label)
    request = orchestrator_request([{"role": "user", "content": context}], config)
    reply = model.create(redact_request(request, Redactor()))
    return RoutingDecision(
        route_of(reply),
        reply.usage.total,
        reply.latency_s,
        reply.backoff_s,
        reply.timeouts,
        reply.timeout_wait_s,
    )


def run_turn(
    *,
    model: Model,
    backend: Any,
    session: Session,
    message: str,
    config: Config = Config(),  # noqa: B008  (frozen dataclass)
    selected_branch: str | None = None,  # the Branch box above the chat
) -> TurnResult:
    if session.authenticated and backend.open_handoff(session):
        return _handoff_open_turn(backend, session, message)
    _drop_stale_hold(backend, session)
    rollout = config.rollout or Rollout()
    versions = {a: rollout.resolve(a, session.session_id) for a in ALLOWLISTS}
    executor = ToolExecutor(backend, allowlists={a: v.allowlist for a, v in versions.items()})
    disabled = config.disabled_agents | rollout.disabled
    sink = RunSink()
    calls: list[CallRecord] = []
    now_label = local_label(backend.now())
    delegations = 0
    unavailable_agent: str | None = None
    specialist_failed = False
    branches = backend.list_branches(session)["branches"]
    sink.branch_choice = is_branch_choice(message, branches)
    selected = None if selected_branch is None else str(selected_branch)
    # A branch named in chat wins over the Branch box until the patient picks one in the box.
    state = session.task_state
    if selected is not None and state.box_branch not in (None, selected):
        state.entities.pop("branch", None)
    in_effect = resolve_branch(session.task_state.entities.get("branch"), branches) or selected
    facts = clinic_facts(branches, in_effect, session.task_state.ids, backend.now())
    outcomes: list[tuple[str, str]] = []
    redactor = Redactor(backend.private_terms(session))

    def record(request: ModelRequest) -> ModelReply:
        reply = model.create(redact_request(request, redactor))
        calls.append(
            CallRecord(
                request.role,
                reply.latency_s,
                reply.usage,
                reply.backoff_s,
                reply.timeouts,
                reply.timeout_wait_s,
            )
        )
        return reply

    def delegate(sess: Session, args: dict[str, Any], run_sink: RunSink) -> dict[str, Any]:
        nonlocal delegations, unavailable_agent, specialist_failed
        if delegations >= config.max_delegations:
            return {"error": "delegation_limit_reached"}
        delegations += 1
        try:
            brief = Brief.model_validate(args)
        except ValueError:
            return {"error": "invalid_brief"}
        if brief.agent in disabled:
            unavailable_agent = brief.agent
            return {
                "error": "agent_unavailable",
                "offer": "handoff_or_clinic_phone",
            }
        named = resolve_branch(brief.entities.branch, branches)
        if named and brief.agent != "faq":  # a question about a branch does not choose it
            # Kept even if the specialist is refused or fails: the patient still chose it.
            sess.task_state.entities["branch"] = brief.entities.branch
            backend.set_turn_branch(sess, named)  # a handoff opened now belongs to that branch
        if not executor.may_use_agent(brief.agent, sess):
            return executor.reject(brief.agent, "delegate", "unauthenticated", sess)
        if sess.authenticated and backend.open_handoff(sess):
            return {"error": "handoff_open"}  # the message goes to staff (gate 18)
        if brief.agent in WRITE_SPECIALISTS:
            blocked = _pending_block(backend, sess, run_sink)
            if blocked:
                return blocked
        result = run_specialist(
            record,
            executor,
            sess,
            brief,
            message,
            now_label,
            run_sink,
            config,
            backend,
            versions[brief.agent],
            selected_branch=selected,
        )
        outcomes.append((brief.agent, result.status))
        _update_task_state(sess.task_state, brief, result, run_sink)
        if result.status == "error":
            specialist_failed = True
        if result.status == "handoff_needed" and not run_sink.urgent:
            return _handoff_from_specialist(executor, sess, brief.agent, result, run_sink)
        if result.status == "error":
            sess.task_state.consecutive_errors += 1
            if sess.task_state.consecutive_errors >= 2:
                return _handoff_after_failures(executor, sess, run_sink)
        else:
            sess.task_state.consecutive_errors = 0
        return {"result": specialist_payload(result)}

    executor.register("delegate", delegate)

    messages: list[dict[str, Any]] = [
        {"role": "user", "content": orchestrator_context(session, message, now_label, facts)}
    ]
    route: str | None = None
    reply_text = FALLBACK_REPLY
    for _ in range(config.max_orchestrator_rounds):
        reply = record(orchestrator_request(messages, config, versions[ORCHESTRATOR]))
        if route is None:
            route = route_of(reply)
        messages.append({"role": "assistant", "content": reply.raw_content})
        if not reply.tool_uses:
            reply_text = reply.text or FALLBACK_REPLY
            pending_type = _pending_type(backend, session)
            if pending_type == "booking" and claims_booked(reply_text):
                reply_text = PENDING_REPLY  # gate: never say booked before the backend confirms
            elif pending_type in PENDING_REPLIES and claims_changed(reply_text):
                reply_text = PENDING_REPLIES[pending_type]  # same gate for a cancel or a move
            elif (unmade := _unmade_change(backend, session, reply_text)) is not None:
                reply_text = _NOTHING_CHANGED_REPLIES[unmade]
            elif pending_type is None:
                # A booking turn that ended with no hold cannot be reporting an earlier visit.
                earlier_visit = not any(
                    agent == BOOKING for agent, _ in outcomes
                ) and backend.has_upcoming_appointment(session)
                if claims_without_hold(reply_text, earlier_visit=earlier_visit):
                    reply_text = NOTHING_HELD_REPLY
            break
        results = []
        for use in reply.tool_uses:
            outcome = executor.call(ORCHESTRATOR, session, use.name, use.input, sink)
            content = outcome["result"] if set(outcome) == {"result"} else outcome
            results.append(tool_result_block(use.id, content))
        messages.append({"role": "user", "content": results})
        if sink.urgent:
            break  # no more model turns: the server answers an urgent message itself

    _show_emergency_card(sink)
    if sink.urgent:
        reply_text = _urgent_reply(backend, session, sink)
    else:
        if specialist_failed:  # A failed check is never described in the model's words
            reply_text = CHECK_FAILED_HANDED_OFF if sink.handoff else CHECK_FAILED_REPLY
        reply_text = _scrub_ids(reply_text, sink.returned_ids)
        reply_text = _count_clarification(executor, session, sink, route or "reply", reply_text)
        for notice in sink.notices:  # the server's no-cover message is never dropped
            if notice not in reply_text:
                reply_text = f"{reply_text}\n\n{notice}"
        reply_text = _language_reply(
            backend,
            session,
            sink,
            message,
            reply_text,
            followed=any(status in ("done", "needs_input") for _, status in outcomes),
        )
        remember(backend, session, message, enabled=config.memory_enabled)  # plan 8.7
    branch_after = resolve_branch(state.entities.get("branch"), branches) or selected
    state.box_branch = branch_after
    return TurnResult(
        reply=reply_text,
        route=route or "reply",
        ui=sink.ui,
        pending_action=sink.pending_action,
        handoff=sink.handoff,
        rejections=executor.rejections,
        calls=calls,
        delegations=delegations,
        versions={a: v.version for a, v in versions.items()},
        tool_errors=executor.tool_errors,
        tool_calls=executor.tool_calls,
        outcomes=outcomes,
        unavailable_agent=None if sink.urgent else unavailable_agent,
        branch_id=branch_after,
    )


CLARIFY_LIMIT = 2  # plan 8.2: after two failed attempts, hand off
HANDOFF_REPLY = (
    "I'm having trouble understanding, so I have asked the branch team to follow up with you."
)
ANONYMOUS_UNCLEAR_REPLY = (
    "I'm having trouble understanding. Please call the branch on {phone}, or verify your phone "
    "number so I can pass this to the team."
)
INTERNAL_ID = re.compile(
    r"\s*\(?\b(?:svc|doc|slot|hold|appt|wait|branch|profile|req|account)-(?=[A-Za-z0-9-]*\d)[A-Za-z0-9-]*\w\)?"
)


def _scrub_ids(text: str, returned_ids: set[str]) -> str:
    """Gate 15: internal ids and tokens are for tools, never for the patient's eyes."""
    for value in sorted(returned_ids, key=len, reverse=True):
        text = re.sub(rf"(?<![\w-]){re.escape(value)}(?![\w-])", "", text)
    text = INTERNAL_ID.sub("", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def _count_clarification(
    executor: ToolExecutor, session: Session, sink: RunSink, route: str, reply: str
) -> str:
    """Plan 8.2: one question per turn; after two that did not lead anywhere, hand off."""
    state = session.task_state
    asked = route == "reply" and sink.handoff is None and reply.rstrip().endswith("?")
    if not asked:
        state.clarifications = 0
        return reply
    if state.clarifications < CLARIFY_LIMIT:
        state.clarifications += 1
        return reply
    state.clarifications = 0
    outcome = executor.call(
        ORCHESTRATOR,
        session,
        "create_handoff",
        {
            "reason_code": "repeated_failure",
            "summary": "The assistant could not tell what is needed.",
        },
        sink,
    )
    if outcome.get("status") == "anonymous":
        return ANONYMOUS_UNCLEAR_REPLY.format(phone=outcome["branch_phone"])
    return HANDOFF_REPLY


def _language_reply(
    backend: Any,
    session: Session,
    sink: RunSink,
    message: str,
    reply: str,
    *,
    followed: bool,
) -> str:
    """Plan 8.1, D25: replies stay English. The first non-English message gets a one-line note;
    one no specialist acted on gets the branch phone as well, and a signed-in patient a handoff
    button (an anonymous visitor cannot open a ticket). The phone is read, never a handoff, so
    no ticket or handoff counter is touched. The urgent path never reaches here, so emergency
    guidance is never diluted or delayed."""
    if not is_non_english(message):
        return reply
    state = session.task_state
    if not state.language_note_shown:
        state.language_note_shown = True
        reply = f"{ENGLISH_ONLY_NOTE}\n\n{reply}"
    if followed or sink.handoff is not None:
        return reply
    reply = f"{reply}\n\n{LANGUAGE_FALLBACK}"
    phone = backend.branch_phones(session)
    if phone:
        reply += LANGUAGE_FALLBACK_PHONE.format(phone=phone)
    if session.authenticated:
        sink.ui.append({"type": "handoff_offer", "reason_code": "patient_request"})
    return reply


def _drop_stale_hold(backend: Any, session: Session) -> None:
    """The backend owns holds. One that expired (or was released elsewhere) is forgotten here,
    so the orchestrator is not told a hold is pending."""
    state = session.task_state
    if not state.hold_id or not session.authenticated:
        return
    pending = backend.pending_action(session)
    if not pending or pending["type"] != "booking" or pending["id"] != state.hold_id:
        state.hold_id = None


def _handoff_open_turn(backend: Any, session: Session, message: str) -> TurnResult:
    """Gate 18: a ticket is open, so the assistant stays out. The message goes to the staff
    inbox, no model is called, and the reply is empty. "Never mind" closes the ticket and the
    assistant resumes."""
    ui: list[dict[str, Any]] = []
    if NEVER_MIND.match(message) and backend.never_mind(session):
        return TurnResult(HANDOFF_CLOSED_REPLY, "handoff_closed", ui, None, None, [], [], 0)
    backend.post_patient_message(session, message)
    status = backend.handoff_status(session)
    if status and status["fallback"]:  # 15 minutes unanswered: the branch phone (D4)
        ui.append({"type": "handoff_status", **status["fallback"]})
    return TurnResult("", "handoff_open", ui, None, status, [], [], 0)


def _handoff_from_specialist(
    executor: ToolExecutor, session: Session, agent: str, result: AgentResult, sink: RunSink
) -> dict[str, Any]:
    """A specialist that returns ``handoff_needed`` gets one ticket, with itself as the source.
    If it already called create_handoff, this updates that ticket in place."""
    request = result.handoff
    outcome = executor.call(
        agent,
        session,
        "create_handoff",
        {
            "reason_code": request.reason_code
            if request and request.reason_code in REASON_CODES
            else "agent_error",  # an unknown code from a model is not trusted as a reason
            "summary": request.summary if request else "The assistant needs staff help.",
        },
        sink,
    )
    session.task_state.consecutive_errors = 0
    return {"result": specialist_payload(result), "handoff": outcome}


def _urgent_reply(backend: Any, session: Session, sink: RunSink) -> str:
    """An urgent message a specialist or the orchestrator caught gets the same server-authored
    guidance as the pre-screen path, never model text. A verified patient's hold or staged
    request is released with a Resume button; an anonymous patient gets no ticket and no OTP."""
    emergency = (sink.handoff or {}).get("emergency") or {}
    notice = emergency.get("message", "If this is an emergency, call 112 or 108 now.")
    if not session.authenticated:
        return notice
    reply, ui, _ = release_for_resume(backend, session, notice)
    sink.ui.extend(ui)
    return reply


def _show_emergency_card(sink: RunSink) -> None:
    """An urgent ticket opened by a tool call still shows the server's emergency guidance."""
    emergency = (sink.handoff or {}).get("emergency")
    if emergency and not any(c["type"] == "emergency_card" for c in sink.ui):
        sink.ui.insert(0, {"type": "emergency_card", **emergency})


def claims_booked(text: str) -> bool:
    """A reply that says a booking is done. "Not booked yet" and "until you confirm" are fine."""
    return bool(_CLAIM.search(_NEGATED.sub("", text)))


def claims_changed(text: str) -> bool:
    """A reply that says a cancellation or move is done."""
    return bool(_CHANGE_CLAIM.search(_CHANGE_NEGATED.sub("", text)))


def claims_without_hold(text: str, *, earlier_visit: bool) -> bool:
    """A reply that reports a hold or booking when nothing is pending. ``earlier_visit``: the
    account has an upcoming appointment the reply may be talking about."""
    text = _NEGATED.sub("", _SLOT_TAKEN.sub("", text.replace("\u2019", "'")))
    patterns = (_NEW_HOLD_CLAIM,) if earlier_visit else (_NEW_HOLD_CLAIM, _DONE_CLAIM)
    return any(_reports(pattern, text) for pattern in patterns)


def _reports(pattern: re.Pattern[str], text: str) -> bool:
    return any(
        not _NOT_A_REPORT.search(re.split(r"[.,;:!?()\n]", text[: match.start()])[-1])
        for match in pattern.finditer(text)
    )


def _unmade_change(backend: Any, session: Session, text: str) -> str | None:
    """The kind of change a reply reports that nothing on the account bears out, if any."""
    text = _CHANGE_NEGATED.sub("", text.replace("\u2019", "'"))
    for kind, (by_assistant, done) in _UNMADE_CHANGES.items():
        if _reports(by_assistant, text) or (
            _reports(done, text) and kind not in backend.changes_made(session)
        ):
            return kind
    return None


def _pending_type(backend: Any, session: Session) -> str | None:
    pending = backend.pending_action(session) if session.authenticated else None
    return pending["type"] if pending else None


def _booking_pending(backend: Any, session: Session) -> bool:
    return _pending_type(backend, session) == "booking"


def _pending_block(backend: Any, session: Session, sink: RunSink) -> dict[str, Any] | None:
    """Gate 17: one pending action. Show it again and ask to confirm or discard first."""
    pending = backend.pending_action(session) if session.authenticated else None
    if pending is None:
        return None
    if pending["type"] == "booking":
        described = backend.describe_hold(session, pending["id"])
    else:  # a staged cancel or reschedule has its own card (#116)
        described = backend.describe_request(session, pending["id"])
    if described is not None:
        sink.ui.append({"type": "appointment", "actions": ["confirm", "discard"], **described})
    return {"error": "pending_action_open", "pending_type": pending["type"]}


def _handoff_after_failures(
    executor: ToolExecutor, session: Session, sink: RunSink
) -> dict[str, Any]:
    """Gate/plan 8.6: a specialist that errors twice in a row hands the patient to staff."""
    outcome = executor.call(
        ORCHESTRATOR,
        session,
        "create_handoff",
        {
            "reason_code": "agent_error",
            "summary": "The assistant could not complete the task.",
        },
        sink,
    )
    session.task_state.consecutive_errors = 0
    return {"error": "specialist_failed_twice", "handoff": outcome}


def specialist_payload(result: AgentResult) -> str:
    body = {
        "status": result.status,
        "facts": result.facts,
        "question": result.question,
        "handoff": result.handoff.model_dump() if result.handoff else None,
        "pending_action": result.pending_action.model_dump() if result.pending_action else None,
        "ui_shown": [component["type"] for component in result.ui],
    }
    return fence("specialist_result", json.dumps(body, sort_keys=True))


# --------------------------------------------------------------------- shared specialist runner


def run_specialist(
    record,
    executor: ToolExecutor,
    session: Session,
    brief: Brief,
    message: str,
    now_label: str,
    sink: RunSink,
    config: Config,
    backend: Any,
    version: AgentVersion | None = None,
    selected_branch: str | None = None,
) -> AgentResult:
    agent = brief.agent
    if agent not in config.live_agents:
        return AgentResult(status="done", facts=[f"stub: the {agent} agent is not built yet"])
    branches = backend.list_branches(session)["branches"]
    preferences = (
        safe_preferences(backend.preferences(session), {b["branch_id"] for b in branches})
        if config.memory_enabled
        else {}
    )
    state = session.task_state
    # The branch in effect: named in this message, then named earlier, then the Branch box, then
    # the saved branch. The Booking Agent is never asked for a branch already in effect.
    in_effect = (
        resolve_branch(brief.entities.branch, branches)
        or resolve_branch(state.entities.get("branch"), branches)
        or (None if selected_branch is None else str(selected_branch))
        or resolve_branch(preferences.get("preferred_branch"), branches)
    )
    if agent == BOOKING:
        asked = _ask_branch(in_effect, branches)
        if asked is not None:
            return asked  # plan 9.2: which branch, when not clear or saved; no model call needed
    facts = clinic_facts(branches, in_effect, state.ids, backend.now())

    ui_from = len(sink.ui)
    pending_before = sink.pending_action
    messages: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": specialist_context(
                brief, session.task_state, message, now_label, preferences, facts
            ),
        }
    ]
    tools = [
        tool
        for tool in (tools_from(version.allowlist) if version else tools_for(agent))
        if tool["name"] != "join_waitlist" or backend.waitlist_enabled
    ]
    tools.append(SUBMIT_RESULT)
    nudged = False
    spent = 0.0
    for _ in range(config.max_specialist_rounds):
        if spent > config.specialist_time_budget_s:
            return error_result("the agent ran out of time")
        try:
            reply = record(
                ModelRequest(
                    agent,
                    version.prompt if version else SPECIALIST_PROMPTS[agent],
                    tools,
                    messages,
                    config.max_tokens,
                )
            )
        except RunLimitReached:
            raise
        except ModelCallFailed as failure:
            if failure.timed_out and config.timeouts_are_errors:
                return error_result("the agent timed out")
            raise
        spent += reply.latency_s
        messages.append({"role": "assistant", "content": reply.raw_content})
        if not reply.tool_uses:
            if nudged:
                return error_result("the agent did not report a result")
            nudged = True
            messages.append({"role": "user", "content": "Call submit_result now."})
            continue
        results = []
        for use in reply.tool_uses:
            if use.name == "submit_result":
                submitted = parse_submitted(use.input)
                if submitted is None:
                    return error_result("the agent returned a malformed result")
                return AgentResult(
                    status=submitted.status,
                    facts=submitted.facts,
                    question=submitted.question,
                    handoff=submitted.handoff if submitted.status == "handoff_needed" else None,
                    pending_action=_new_pending(sink, pending_before),
                    ui=sink.ui[ui_from:],
                )
            outcome = executor.call(agent, session, use.name, use.input, sink)
            _remember_lookup(state, sink, use.name, use.input, outcome)
            results.append(tool_result_block(use.id, outcome))
        messages.append({"role": "user", "content": results})
    return error_result("the agent ran out of tool rounds")


def _remember_lookup(
    state: TaskState, sink: RunSink, tool: str, args: dict[str, Any], outcome: dict[str, Any]
) -> None:
    """A slot lookup that worked keeps its service and branch ids for the next turn,
    and a no-cover answer's message is kept for the reply: the server says it, not the model."""
    if tool != "get_availability" or "error" in outcome:
        return
    if args.get("service_id") and args.get("branch_id"):
        state.ids["service_id"] = str(args["service_id"])
        state.ids["branch_id"] = str(args["branch_id"])
    if outcome.get("reason") == "no_cover_at_requested_time" and outcome.get("message"):
        sink.notices.append(outcome["message"])


def _ask_branch(in_effect: str | None, branches: list[dict[str, Any]]) -> AgentResult | None:
    if in_effect:
        return None
    names = " or ".join(b["name"] for b in branches)
    return AgentResult(
        status="needs_input",
        facts=["The branch is not stated and not saved."],
        question=f"Which branch would you like: {names}?",
    )


def _new_pending(sink: RunSink, before: dict[str, str] | None) -> PendingAction | None:
    pending = sink.pending_action
    return PendingAction(**pending) if pending and pending != before else None


def _update_task_state(state: TaskState, brief: Brief, result: AgentResult, sink: RunSink) -> None:
    """Server-derived: sticky routing, gathered entities, offered times and the hold."""
    if brief.agent == "faq":
        return  # a question is answered and the flow in progress is kept (plan 9.10)
    if result.status in ("handoff_needed", "error"):
        state.active_agent = None
        return
    if brief.entities.service and brief.entities.service != state.entities.get("service"):
        state.ids.pop("service_id", None)  # a different service: its kept id no longer applies
    state.active_agent = brief.agent
    state.entities |= brief.entities.model_dump(exclude_none=True, exclude={"slot_choice"})
    if sink.shown_slots:
        state.offered_slots = sink.shown_slots
    if result.pending_action and result.pending_action.type == "booking":
        state.hold_id = result.pending_action.id
    state.last_question = result.question
