"""Shared rollout state in PostgreSQL, and the control actions that change it (issue #113).

PostgreSQL is the one source of truth for which version of each agent is live and which are
disabled, so every API worker and every restart agrees. A change and its audit entry commit in
one transaction. Rows hold agent names, version labels and a percentage: no message text, names
or phones, and audit entries carry the same and the operator's user id.
"""

import logging
from collections.abc import Callable
from datetime import datetime

from assistant.rollout import (
    CANDIDATES,
    AgentState,
    RolloutRefused,
    apply_change,
)
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.audit import write_audit
from app.metrics import Metrics

log = logging.getLogger(__name__)

ACTIONS = ("canary", "promote", "rollback", "disable", "enable")


class UnknownAgent(Exception):
    pass


def _state(row) -> AgentState:
    return AgentState(
        disabled=row.disabled,
        stable=row.stable_version,
        previous=row.previous_version,
        canary=row.canary_version,
        percent=row.canary_percent,
    )


def _describe(state: AgentState) -> dict:
    return {
        "disabled": state.disabled,
        "stable": state.stable,
        "previous": state.previous,
        "canary": state.canary,
        "percent": state.percent,
    }


class PgRolloutStore:
    """What a worker reads. Raises when the database cannot be read."""

    def __init__(self, engine: Engine):
        self._engine = engine

    def load(self) -> dict[str, AgentState]:
        with self._engine.connect() as conn:
            rows = conn.execute(text("SELECT * FROM agent_rollout")).all()
        return {r.agent: _state(r) for r in rows}


class RolloutControl:
    """The control actions behind ``/admin/agent-rollout``."""

    def __init__(
        self,
        engine: Engine,
        now: Callable[[], datetime],
        metrics: Metrics,
        on_change: Callable[[], None] = lambda: None,
    ):
        self._engine = engine
        self._now = now
        self._metrics = metrics
        self._on_change = on_change

    def state(self) -> dict[str, dict]:
        stored = PgRolloutStore(self._engine).load()
        return {a: _describe(stored.get(a, AgentState())) for a in CANDIDATES}

    def change(
        self, actor_id: int, agent: str, action: str, *, version: str | None = None,
        percent: int | None = None,
    ) -> dict:  # fmt: skip
        if agent not in CANDIDATES:
            raise UnknownAgent(agent)
        if action == "canary" and version not in CANDIDATES[agent]:
            raise RolloutRefused("unknown_version")
        with self._engine.begin() as conn:
            conn.execute(
                text("INSERT INTO agent_rollout (agent) VALUES (:a) ON CONFLICT DO NOTHING"),
                {"a": agent},
            )
            row = conn.execute(
                text("SELECT * FROM agent_rollout WHERE agent = :a FOR UPDATE"), {"a": agent}
            ).one()
            before = _state(row)
            after = apply_change(before, action, version=version, percent=percent)
            conn.execute(
                text(
                    "UPDATE agent_rollout SET disabled = :d, stable_version = :s, "
                    "previous_version = :p, canary_version = :c, canary_percent = :pc, "
                    "updated_at = :at WHERE agent = :a"
                ),
                {
                    "d": after.disabled,
                    "s": after.stable,
                    "p": after.previous,
                    "c": after.canary,
                    "pc": after.percent,
                    "at": self._now(),
                    "a": agent,
                },
            )
            write_audit(
                conn,
                actor=f"user:{actor_id}",
                action=f"rollout.{action}",
                entity="agent_rollout",
                entity_id=agent,
                at=self._now(),
                before=_describe(before),
                after=_describe(after),
            )
        self._on_change()
        try:
            self._metrics.inc(f"rollout_{action}")
        except Exception as exc:  # a metrics failure never undoes a committed change
            log.error("rollout metric failed: %s", type(exc).__name__)
        return _describe(after)
