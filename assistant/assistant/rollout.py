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
from dataclasses import dataclass
from threading import Lock

from .allowlists import ALLOWLISTS, CANCELLATION, FAQ, ORCHESTRATOR, RESCHEDULE
from .allowlists import BOOKING as BOOKING_AGENT
from .prompts import (
    BOOKING_PROMPT,
    CANCELLATION_PROMPT,
    FAQ_PROMPT,
    ORCHESTRATOR_PROMPT,
    RESCHEDULE_PROMPT,
)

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
        """A hash of the prompt and the allowlist: changes when either does."""
        body = self.prompt + "\n" + ",".join(sorted(self.allowlist))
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
