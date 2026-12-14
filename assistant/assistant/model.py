"""The model seam: one interface, a real Messages API adapter and a scripted double.

The runtime only sees ``Model.create``. Each implementation measures its own latency, so the
spike can add up model time without caring where the reply came from.
"""

from __future__ import annotations

import copy
import itertools
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    @property
    def total(self) -> int:
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_read_input_tokens
            + self.cache_creation_input_tokens
        )


@dataclass(frozen=True)
class ToolUse:
    id: str
    name: str
    input: dict[str, Any]


@dataclass
class ModelRequest:
    role: str  # "orchestrator", "booking" or "single": a label for the run record only
    system: str
    tools: list[dict[str, Any]]
    messages: list[dict[str, Any]]
    max_tokens: int = 1024


@dataclass
class ModelReply:
    text: str = ""
    tool_uses: list[ToolUse] = field(default_factory=list)
    stop_reason: str = "end_turn"
    usage: Usage = field(default_factory=Usage)
    latency_s: float = 0.0  # the one request that answered; never includes waiting to retry
    raw_content: Any = None  # appended unchanged to the history as the assistant turn
    backoff_s: float = 0.0  # time spent waiting to retry before this reply (kept out of latency)
    attempts: int = 1
    timeouts: int = 0  # attempts that timed out before this reply
    timeout_wait_s: float = 0.0  # time those attempts ran; in neither latency_s nor backoff_s


class ModelCallFailed(Exception):
    """A request that failed for good: not retryable, or still failing after the retries.

    Carries numbers and a redacted, short reason only. No prompt text, no key.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        attempts: int = 1,
        backoff_s: float = 0.0,
        retryable: bool = False,
        timeouts: int = 0,
        timeout_wait_s: float = 0.0,
        timed_out: bool = False,
    ):
        super().__init__(message)
        self.status = status
        self.attempts = attempts
        self.backoff_s = backoff_s
        self.retryable = retryable
        self.timeouts = timeouts
        self.timeout_wait_s = timeout_wait_s
        self.timed_out = timed_out  # the final attempt timed out


class RunLimitReached(ModelCallFailed):
    """The overall time limit of a run ran out. A ``ModelCallFailed`` so that the tool executor
    lets it out of a specialist; the spike's loops stop on it and write a partial record."""


class Model(Protocol):
    def create(self, request: ModelRequest) -> ModelReply: ...


# ---------------------------------------------------------------- scripted model (tests)

_ids = itertools.count(1)


def say(text: str, *, usage: Usage | None = None, latency_s: float = 0.0) -> ModelReply:
    return ModelReply(
        text=text,
        usage=usage or Usage(),
        latency_s=latency_s,
        raw_content=[{"type": "text", "text": text}],
    )


def calls(
    *tool_calls: tuple[str, dict[str, Any]],
    usage: Usage | None = None,
    latency_s: float = 0.0,
) -> ModelReply:
    uses = [ToolUse(f"toolu_{next(_ids)}", name, args) for name, args in tool_calls]
    return ModelReply(
        tool_uses=uses,
        stop_reason="tool_use",
        usage=usage or Usage(),
        latency_s=latency_s,
        raw_content=[
            {"type": "tool_use", "id": use.id, "name": use.name, "input": use.input} for use in uses
        ],
    )


class ScriptedModel:
    """Replies from a fixed script. A step is a reply or a function of the request.

    ``requests`` keeps a snapshot of every request, so tests can check what a model was
    shown: which tools, which brief, which fenced text.
    """

    def __init__(self, script: list[ModelReply | Callable[[ModelRequest], ModelReply]]):
        self._script = list(script)
        self.requests: list[ModelRequest] = []

    @property
    def remaining(self) -> int:
        return len(self._script)

    def create(self, request: ModelRequest) -> ModelReply:
        self.requests.append(copy.deepcopy(request))
        if not self._script:
            raise AssertionError(f"scripted model has no step left for a {request.role} call")
        step = self._script.pop(0)
        return step(self.requests[-1]) if callable(step) else step


# ---------------------------------------------------------------- Messages API adapter


CACHE = {"type": "ephemeral"}


def _cached_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cache the system prompt and tool list, which repeat on every call, so NFR-02/03 timings
    match production. The mark goes on the last tool and the caller's list is left alone."""
    if not tools:
        return tools
    return [*tools[:-1], {**tools[-1], "cache_control": CACHE}]


class AnthropicModel:
    """Calls the Anthropic Messages API. Needs credentials in the environment."""

    def __init__(self, client: Any, model: str, thinking: dict[str, Any] | None):
        self._client = client
        self._model = model
        self._thinking = thinking

    def create(self, request: ModelRequest) -> ModelReply:
        extra: dict[str, Any] = {"thinking": self._thinking} if self._thinking else {}
        started = time.perf_counter()
        response = self._client.messages.create(
            model=self._model,
            max_tokens=request.max_tokens,
            system=[{"type": "text", "text": request.system, "cache_control": CACHE}],
            tools=_cached_tools(request.tools),
            messages=request.messages,
            **extra,
        )
        latency_s = time.perf_counter() - started
        text = "".join(block.text for block in response.content if block.type == "text")
        tool_uses = [
            ToolUse(block.id, block.name, dict(block.input))
            for block in response.content
            if block.type == "tool_use"
        ]
        usage = response.usage
        return ModelReply(
            text=text,
            tool_uses=tool_uses,
            stop_reason=response.stop_reason or "end_turn",
            usage=Usage(
                input_tokens=usage.input_tokens or 0,
                output_tokens=usage.output_tokens or 0,
                cache_read_input_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
                cache_creation_input_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            ),
            latency_s=latency_s,
            raw_content=response.content,
        )
