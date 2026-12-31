"""The tool executor: every tool call from every agent goes through here.

It enforces the per-agent allowlist and the authentication check, and records each rejection
(metadata only, never arguments, which may hold health details). The backend re-checks
ownership and policy on its own, so a mistake here cannot bypass a rule.
"""

from __future__ import annotations

import hashlib
import inspect
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .allowlists import ALLOWLISTS, ANONYMOUS_AGENTS
from .model import ModelCallFailed
from .stub_backend import BackendError

if TYPE_CHECKING:
    from .runtime import Session

logger = logging.getLogger("assistant.executor")
alert_logger = logging.getLogger("assistant.alerts")

BACKEND_TOOLS = (
    "list_branches",
    "search_services",
    "get_service_details",
    "search_doctors",
    "get_doctor",
    "get_availability",
    "list_my_profiles",
    "hold_slot",
    "release_hold",
    "join_waitlist",
    "create_handoff",
    "get_my_appointments",
    "get_appointment",
    "get_policy",
    "get_branch_info",
    "request_cancel",
    "request_reschedule",
)

# Tools that stage a pending action; the sink records which kind the patient must confirm.
STAGING_TOOLS = {"hold_slot": "booking", "request_cancel": "cancellation",
                 "request_reschedule": "reschedule"}  # fmt: skip


def session_hash(session_id: str) -> str:
    """Session IDs are hashed wherever they are logged or alerted (plan 8.5 gate 13)."""
    return hashlib.sha256(session_id.encode()).hexdigest()[:12]


class InvalidArguments(Exception):
    """A tool call whose arguments do not fit the tool."""


@dataclass(frozen=True)
class Rejection:
    agent: str
    tool: str
    reason: str  # "not_allowed" or "unauthenticated"
    session_hash: str = field(default="", compare=False)


@dataclass
class RunSink:
    """What the server collected during a turn: UI components, the pending action, handoff."""

    ui: list[dict[str, Any]] = field(default_factory=list)
    shown_slots: list[dict[str, str]] = field(default_factory=list)
    pending_action: dict[str, str] | None = None
    handoff: dict[str, Any] | None = None
    # What a read tool returned this turn: the grounding gate (plan 8.5 gate 10) lets a price or
    # policy card through only after the matching read.
    read_services: set[tuple[str, str | None]] = field(default_factory=set)
    read_policies: set[str] = field(default_factory=set)
    returned_ids: set[str] = field(default_factory=set)  # ids the backend gave this turn
    urgent: bool = False  # a model raised reason "urgent": the server runs the urgent flow
    notices: list[str] = field(default_factory=list)  # server text the reply must keep
    branch_choice: bool = False  # the patient's message only picks a branch: no model urgent


Handler = Callable[["Session", dict[str, Any], RunSink], dict[str, Any]]
Alert = Callable[[Rejection], None]


def log_alert(rejection: Rejection) -> None:
    """The default alert: one error line with agent, tool and hashed session. Never arguments."""
    alert_logger.error(
        "ALERT allowlist_violation agent=%s tool=%r reason=%s session=%s",
        rejection.agent,
        rejection.tool,
        rejection.reason,
        rejection.session_hash,
    )


class ToolExecutor:
    def __init__(
        self,
        backend: Any,
        *,
        allowlists: dict[str, frozenset[str]] | None = None,
        anonymous_agents: frozenset[str] = ANONYMOUS_AGENTS,
        alert: Alert = log_alert,
    ):
        self._alert = alert
        self._allowlists = allowlists if allowlists is not None else ALLOWLISTS
        self._anonymous_agents = anonymous_agents
        self.rejections: list[Rejection] = []
        self.tool_errors: list[tuple[str, str, str]] = []  # agent, tool, error code only
        self.tool_calls: dict[str, int] = {}  # agent -> calls it attempted
        self._handlers: dict[str, Handler] = {
            name: self._backend_handler(backend, name) for name in BACKEND_TOOLS
        }
        self._handlers["present_slots"] = lambda s, a, sink: _present_slots(backend, s, a, sink)
        self._handlers["present_service"] = lambda s, a, sink: _present_service(backend, s, a, sink)
        self._handlers["present_policy"] = lambda s, a, sink: _present_policy(backend, s, a, sink)
        self._handlers["present_appointment"] = lambda s, a, sink: _present_appointment(
            backend, s, a, sink
        )

    def register(self, name: str, handler: Handler) -> None:
        self._handlers[name] = handler

    def may_use_agent(self, agent: str, session: Session) -> bool:
        """The check behind ``delegate``: scheduling agents wait for OTP verification."""
        return session.authenticated or agent in self._anonymous_agents

    def reject(self, agent: str, tool: str, reason: str, session: Session) -> dict[str, Any]:
        rejection = Rejection(agent, tool, reason, session_hash(session.session_id))
        self.rejections.append(rejection)
        logger.warning(
            "tool rejected agent=%s tool=%r reason=%s session=%s",
            agent,
            tool,
            reason,
            rejection.session_hash,
        )
        self._alert(rejection)
        return {"error": "tool_not_permitted"}

    def _failed(self, agent: str, tool: str, code: str) -> dict[str, Any]:
        self.tool_errors.append((agent, tool, code))  # never the arguments
        return {"error": code}

    def call(
        self, agent: str, session: Session, tool: str, args: dict[str, Any], sink: RunSink
    ) -> dict[str, Any]:
        self.tool_calls[agent] = self.tool_calls.get(agent, 0) + 1
        if tool not in self._allowlists.get(agent, frozenset()):
            return self.reject(agent, tool, "not_allowed", session)
        if not self.may_use_agent(agent, session):
            return self.reject(agent, tool, "unauthenticated", session)
        handler = self._handlers.get(tool)
        if handler is None:
            return self._failed(agent, tool, "tool_not_available")
        if tool == "create_handoff":
            # The server names the source agent: it is the caller, never a model argument.
            # Priority and branch also stay server-side: only the pre-screen flow sets them.
            args = {
                k: v for k, v in args.items() if k not in ("priority", "branch_id", "source_agent")
            } | {"source_agent": agent}
            if args.get("reason_code") == "urgent" and sink.branch_choice:
                # Models see only the latest message, and the pre-screen has already read it.
                return self._failed(agent, tool, "branch_choice_is_not_urgent")
        try:
            result = handler(session, args, sink)
            if tool == "create_handoff" and args.get("reason_code") == "urgent":
                sink.urgent = True
            return result
        except BackendError as refusal:
            return self._failed(agent, tool, refusal.code)
        except InvalidArguments:
            return self._failed(agent, tool, "invalid_arguments")
        except ModelCallFailed:
            raise  # a model call that failed for good is the turn's failure, not a tool error
        except Exception as exc:
            logger.error("tool failed agent=%s tool=%r error=%s", agent, tool, type(exc).__name__)
            return self._failed(agent, tool, "tool_failed")

    @staticmethod
    def _backend_handler(backend: Any, name: str) -> Handler:
        def handler(session: Session, args: dict[str, Any], sink: RunSink) -> dict[str, Any]:
            method = getattr(backend, name)
            try:
                inspect.signature(method).bind(session, **args)
            except TypeError as exc:
                raise InvalidArguments from exc
            result = method(session, **args)
            _note_read(name, args, result, sink)
            if name in STAGING_TOOLS:
                staged_id = result["hold_id"] if name == "hold_slot" else result["request_id"]
                sink.pending_action = {"type": STAGING_TOOLS[name], "id": staged_id}
            if name == "release_hold":
                _forget_released_hold(session, sink, str(args.get("hold_id", "")))
            if name == "create_handoff" and not (sink.handoff or {}).get("emergency"):
                sink.handoff = result
            return result

        return handler


def _forget_released_hold(session: Session, sink: RunSink, hold_id: str) -> None:
    """A released hold is no longer pending: later turns must not be told it is."""
    pending = sink.pending_action or {}
    if pending.get("type") == "booking" and pending.get("id") == hold_id:
        sink.pending_action = None
    if session.task_state.hold_id == hold_id:
        session.task_state.hold_id = None


def _present_slots(backend: Any, session: Session, args: dict[str, Any], sink: RunSink):
    tokens = args.get("slot_tokens")
    if not isinstance(tokens, list):
        raise InvalidArguments("slot_tokens")
    shown = [d for t in tokens[:6] if (d := backend.describe_slot(session, str(t)))]
    if not shown:
        return {"error": "no_valid_slots"}
    sink.ui.append({"type": "slots", "slots": shown})
    sink.shown_slots = [{"slot_token": d["slot_token"], "label": d["local_label"]} for d in shown]
    return {"presented": len(shown)}


def _present_appointment(backend: Any, session: Session, args: dict[str, Any], sink: RunSink):
    if args.get("request_id"):  # a staged cancel or reschedule has its own card
        described = backend.describe_request(session, str(args["request_id"]))
        if described is None:
            return {"error": "unknown_request"}
    else:
        described = backend.describe_hold(session, str(args.get("hold_id", "")))
        if described is None:
            return {"error": "unknown_hold"}
    # Doctor, service, date and time only: no patient name or health detail (plan 8.4).
    sink.ui.append({"type": "appointment", "actions": ["confirm", "discard"], **described})
    return {"presented": True}


def _note_read(tool: str, args: dict[str, Any], result: dict[str, Any], sink: RunSink) -> None:
    """Remember what was read, and which backend ids the patient must never see in a reply."""
    if tool == "get_service_details":
        sink.read_services.add((str(args.get("service_id")), args.get("doctor_id")))
    elif tool == "get_policy":
        sink.read_policies.add(str(args.get("key")))
    sink.returned_ids |= _ids_in(result)


def _ids_in(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if (key.endswith("_id") or key == "slot_token") and isinstance(item, str) and item:
                if len(item) >= 6 or not item.isdigit():
                    found.add(item)
            else:
                found |= _ids_in(item)
    elif isinstance(value, list):
        for item in value:
            found |= _ids_in(item)
    return found


def _present_service(backend: Any, session: Session, args: dict[str, Any], sink: RunSink):
    service_id, doctor_id = str(args.get("service_id", "")), args.get("doctor_id")
    if (service_id, doctor_id) not in sink.read_services:
        return {"error": "read_first"}
    # The server re-reads the backend: the price and duration are never the model's words.
    details = backend.get_service_details(
        session, **({"service_id": service_id} | ({"doctor_id": doctor_id} if doctor_id else {}))
    )
    card: dict[str, Any] = {
        "type": "service",
        "name": details["name"],
        "duration_min": details["duration_min"],
        "prep_instructions": details.get("prep_instructions", ""),
        "price": details["price"],
        "currency": details["currency"],
        "price_kind": details["price_kind"],
    }
    if doctor_id:
        doctor = backend.get_doctor(session, doctor_id)
        card["doctor_name"] = doctor.get("display_name") or doctor["name"]
    sink.ui.append(card)
    return {"presented": True}


def _present_policy(backend: Any, session: Session, args: dict[str, Any], sink: RunSink):
    key = str(args.get("key", ""))
    if key not in sink.read_policies:
        return {"error": "read_first"}
    policy = backend.get_policy(session, key)
    sink.ui.append({"type": "policy", "key": key, "title": policy["title"], "body": policy["body"]})
    return {"presented": True}
