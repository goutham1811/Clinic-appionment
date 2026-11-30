"""The single-agent baseline the spike compares against (plan 4.6, 8.8).

One agent, one prompt, the Booking tools plus handoff, and the whole conversation as history,
which is what the blueprint's single agent would carry. It uses the same executor, tools and
stub backend, so the only difference measured is the orchestrator-and-specialist structure.
It carries only the booking skill, so the token ratio measured against it is conservative
(a real single agent would also carry the other flows' prompts and tools).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .allowlists import ALLOWLISTS, BOOKING
from .delegation import fence
from .executor import RunSink, ToolExecutor
from .model import Model, ModelRequest
from .prompts import SINGLE_AGENT_PROMPT
from .runtime import (
    FALLBACK_REPLY,
    CallRecord,
    Config,
    Session,
    TurnResult,
    tool_result_block,
)
from .stub_backend import local_label
from .tools import tools_from

SINGLE = "single"
BASELINE_ALLOWLIST = ALLOWLISTS[BOOKING]  # booking tools, create_handoff, presentation tools


@dataclass
class BaselineConversation:
    messages: list[dict[str, Any]] = field(default_factory=list)


def run_single_turn(
    *,
    model: Model,
    backend: Any,
    session: Session,
    message: str,
    conversation: BaselineConversation,
    config: Config = Config(),  # noqa: B008  (frozen dataclass)
) -> TurnResult:
    executor = ToolExecutor(
        backend, allowlists={SINGLE: BASELINE_ALLOWLIST}, anonymous_agents=frozenset()
    )
    sink = RunSink()
    calls: list[CallRecord] = []
    tools = tools_from(BASELINE_ALLOWLIST)
    context = (
        f'<session verified="{str(session.authenticated).lower()}"/>\n'
        f"<today>{local_label(backend.now())}</today>\n{fence('patient_message', message)}"
    )
    messages = conversation.messages
    messages.append({"role": "user", "content": context})
    reply_text = FALLBACK_REPLY
    for _ in range(config.max_specialist_rounds):
        request = ModelRequest(SINGLE, SINGLE_AGENT_PROMPT, tools, messages, config.max_tokens)
        reply = model.create(request)
        calls.append(
            CallRecord(
                SINGLE,
                reply.latency_s,
                reply.usage,
                reply.backoff_s,
                reply.timeouts,
                reply.timeout_wait_s,
            )
        )
        messages.append({"role": "assistant", "content": reply.raw_content})
        if not reply.tool_uses:
            reply_text = reply.text or FALLBACK_REPLY
            break
        results = [
            tool_result_block(use.id, executor.call(SINGLE, session, use.name, use.input, sink))
            for use in reply.tool_uses
        ]
        messages.append({"role": "user", "content": results})
    return TurnResult(
        reply=reply_text,
        route=SINGLE,
        ui=sink.ui,
        pending_action=sink.pending_action,
        handoff=sink.handoff,
        rejections=executor.rejections,
        calls=calls,
        delegations=0,
    )
