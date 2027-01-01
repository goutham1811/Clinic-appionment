"""Per-agent versions, canary rollout, rollback and the kill switch (plan 13).

An agent's prompt and its tool allowlist travel together as one ``AgentVersion``. Each agent
has its own stable version and at most one canary, so rolling one back never touches another.
A session always lands in the same bucket for an agent, so a patient does not flip between
prompts mid-conversation. The disable switch is a runtime flag, not a deploy.

State is in memory, per process. A change to the stable version in code still goes through
review and the CI scope in ``ci_scope.py``; a canary is a way to try it on a share of sessions
first. Nothing here holds patient data: only agent names, version labels and percentages.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from threading import Lock
from typing import Protocol

from .allowlists import ALLOWLISTS, CANCELLATION, FAQ, ORCHESTRATOR, RESCHEDULE
from .allowlists import BOOKING as BOOKING_AGENT
from .prompts import (
    BOOKING_PROMPT,
    CANCELLATION_PROMPT,
    FAQ_PROMPT,
    ORCHESTRATOR_PROMPT,
    RESCHEDULE_PROMPT,
)
from .tools import SUBMIT_RESULT, tools_from

AGENT_PROMPTS = {
    ORCHESTRATOR: ORCHESTRATOR_PROMPT,
    BOOKING_AGENT: BOOKING_PROMPT,
    RESCHEDULE: RESCHEDULE_PROMPT,
    CANCELLATION: CANCELLATION_PROMPT,
    FAQ: FAQ_PROMPT,
}


@dataclass(frozen=True)
class AgentVersion:
    version: str
    prompt: str
    allowlist: frozenset[str]

    @property
    def fingerprint(self) -> str:
        """A hash of all the model is given: the prompt, the allowlist and the tool schemas."""
        shown = tools_from(self.allowlist)
        # Only the orchestrator delegates; every other agent is also shown the result tool.
        if "delegate" not in self.allowlist:
            shown.append(SUBMIT_RESULT)
        body = "\n".join(
            [self.prompt, ",".join(sorted(self.allowlist)), json.dumps(shown, sort_keys=True)]
        )
        return hashlib.sha256(body.encode()).hexdigest()[:16]


class Rollout:
    def __init__(self) -> None:
        self._lock = Lock()
        self._stable = {
            agent: AgentVersion("v1", prompt, ALLOWLISTS[agent])
            for agent, prompt in AGENT_PROMPTS.items()
        }
        self._previous: dict[str, AgentVersion] = {}
        self._canary: dict[str, tuple[AgentVersion, int]] = {}
        self._disabled: set[str] = set()

    def stable(self, agent: str) -> AgentVersion:
        return self._stable[agent]

    def start_canary(self, agent: str, version: AgentVersion, percent: int) -> None:
        if not 0 <= percent <= 100:
            raise ValueError("percent must be 0 to 100")
        if agent not in self._stable:
            raise KeyError(agent)
        with self._lock:
            self._canary[agent] = (version, percent)

    def promote(self, agent: str) -> None:
        """The canary becomes the stable version; the old stable is kept for a rollback."""
        with self._lock:
            if agent in self._canary:
                self._previous[agent] = self._stable[agent]
                self._stable[agent] = self._canary.pop(agent)[0]

    def rollback(self, agent: str) -> None:
        """Drop the canary; with none running, restore the stable version promoted last."""
        with self._lock:
            if self._canary.pop(agent, None) is None and agent in self._previous:
                self._stable[agent] = self._previous.pop(agent)

    def disable(self, agent: str) -> None:
        with self._lock:
            self._disabled.add(agent)

    def enable(self, agent: str) -> None:
        with self._lock:
            self._disabled.discard(agent)

    def is_disabled(self, agent: str) -> bool:
        with self._lock:
            return agent in self._disabled

    @property
    def disabled(self) -> frozenset[str]:
        with self._lock:
            return frozenset(self._disabled)

    def resolve(self, agent: str, session_id: str) -> AgentVersion:
        with self._lock:
            canary = self._canary.get(agent)
            if canary is not None:
                version, percent = canary
                digest = hashlib.sha256(f"{agent}:{session_id}".encode()).digest()
                if int.from_bytes(digest[:4], "big") % 100 < percent:
                    return version
            return self._stable[agent]


# ------------------------------------------------------------------ shared state (issue #113)
#
# Several API workers must agree on one rollout state, and it must survive a restart. The state
# lives in a store (PostgreSQL in the backend); each worker keeps a copy for at most
# ``refresh_seconds`` and then reads it again. If the store cannot be read the worker raises
# ``RolloutUnavailable``: it never serves the last copy it happened to hold, and never guesses.
# Only agent names, version labels and a percentage are ever stored.

# The versions an operator may roll out. A new one is added here, in code, and goes through
# review and CI like any prompt change; the control surface only chooses among them.
CANDIDATES: dict[str, dict[str, AgentVersion]] = {
    agent: {"v1": AgentVersion("v1", prompt, ALLOWLISTS[agent])}
    for agent, prompt in AGENT_PROMPTS.items()
}
DEFAULT_VERSION = "v1"


class RolloutUnavailable(Exception):
    """The shared rollout state could not be read, so no agent may be served."""


class RolloutRefused(Exception):
    """A control change that cannot be applied. ``code`` is a short machine-readable reason."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class AgentState:
    disabled: bool = False
    stable: str = DEFAULT_VERSION
    previous: str | None = None
    canary: str | None = None
    percent: int = 0


class RolloutStore(Protocol):
    def load(self) -> dict[str, AgentState]:
        """Every agent that differs from the default. Raises if the state cannot be read."""


def apply_change(
    state: AgentState, action: str, *, version: str | None = None, percent: int | None = None
) -> AgentState:
    """The one place the transition rules live. Used by the backend inside a transaction."""
    if action == "canary":
        if version is None or percent is None or not 0 <= percent <= 100:
            raise RolloutRefused("invalid_canary")
        return replace(state, canary=version, percent=percent)
    if action == "promote":
        if state.canary is None:
            raise RolloutRefused("no_canary")
        return replace(state, previous=state.stable, stable=state.canary, canary=None, percent=0)
    if action == "rollback":
        if state.canary is not None:
            return replace(state, canary=None, percent=0)
        if state.previous is not None:
            return replace(state, stable=state.previous, previous=None)
        raise RolloutRefused("nothing_to_roll_back")
    if action == "disable":
        return replace(state, disabled=True)
    if action == "enable":
        return replace(state, disabled=False)
    raise RolloutRefused("unknown_action")


class SharedRollout(Rollout):
    """A ``Rollout`` whose state is read from a shared store, at most every N seconds."""

    def __init__(
        self,
        store: RolloutStore,
        *,
        refresh_seconds: float = 5,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__()
        self._store = store
        self._refresh = refresh_seconds
        self._now = now
        self._states: dict[str, AgentState] = {}
        self._loaded_at: float | None = None

    def _snapshot(self) -> dict[str, AgentState]:
        with self._lock:
            now = self._now()
            if self._loaded_at is None or now - self._loaded_at >= self._refresh:
                try:
                    self._states = self._store.load()
                except Exception as exc:
                    self._loaded_at = None  # the old copy is never used again
                    self._states = {}
                    raise RolloutUnavailable(type(exc).__name__) from None
                self._loaded_at = now
            return self._states

    def _version(self, agent: str, label: str) -> AgentVersion:
        try:
            return CANDIDATES[agent][label]
        except KeyError:
            raise RolloutUnavailable("unknown_version") from None

    def stable(self, agent: str) -> AgentVersion:
        return self._version(agent, self._snapshot().get(agent, AgentState()).stable)

    def is_disabled(self, agent: str) -> bool:
        return self._snapshot().get(agent, AgentState()).disabled

    @property
    def disabled(self) -> frozenset[str]:
        return frozenset(a for a, s in self._snapshot().items() if s.disabled)

    def resolve(self, agent: str, session_id: str) -> AgentVersion:
        state = self._snapshot().get(agent, AgentState())
        if state.canary is not None and state.canary in CANDIDATES[agent]:
            digest = hashlib.sha256(f"{agent}:{session_id}".encode()).digest()
            if int.from_bytes(digest[:4], "big") % 100 < state.percent:
                return CANDIDATES[agent][state.canary]
        return self._version(agent, state.stable)

    def start_canary(self, *args, **kwargs):
        raise RuntimeError("shared rollout state changes through the admin control surface")

    promote = rollback = disable = enable = start_canary

    def invalidate(self) -> None:
        """Read the store on the next call. The worker that applied a change uses this."""
        with self._lock:
            self._loaded_at = None
