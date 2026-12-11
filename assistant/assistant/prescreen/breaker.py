"""A circuit breaker for the stage 2 classifier (plan 8.2, D50).

After ``failure_threshold`` consecutive failures the breaker opens and the classifier is not
called for ``open_seconds``. It then lets exactly one call through as a probe: a success closes
the breaker, a failure opens it for another full period. It reads time from the ``Clock`` seam,
so tests move time without waiting.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

from ..clock import Clock
from .storage import BreakerState, InMemoryStorage, PrescreenStorage


class CircuitBreaker:
    """The state lives in ``storage`` so every worker sees the same breaker (issue #118)."""

    def __init__(
        self,
        clock: Clock,
        *,
        failure_threshold: int = 3,
        open_seconds: float = 60.0,
        storage: PrescreenStorage | None = None,
    ):
        self._clock = clock
        self._threshold = failure_threshold
        self._open_seconds = open_seconds
        self._open_for = timedelta(seconds=open_seconds)
        self._storage = storage or InMemoryStorage()
        self._seen = BreakerState()

    def allow(self) -> bool:
        """May the classifier be called now? Claims the probe when the open period is over."""
        state = self._seen = self._storage.breaker_state()
        if state.opened_at is None:
            return True
        if state.probing or self._clock.now() - state.opened_at < self._open_for:
            return False
        return self._storage.claim_probe(self._open_seconds)

    def record_success(self) -> None:
        if self._seen != BreakerState():
            self._storage.save_breaker_state(BreakerState())

    def record_failure(self) -> None:
        state = self._storage.breaker_state()
        failures = state.failures + 1
        if state.probing or failures >= self._threshold:
            self._storage.save_breaker_state(BreakerState(failures, self._clock.now(), False))
        else:
            self._storage.save_breaker_state(replace(state, failures=failures))
