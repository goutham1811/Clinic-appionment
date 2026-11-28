"""A circuit breaker for the stage 2 classifier (plan 8.2, D50).

After ``failure_threshold`` consecutive failures the breaker opens and the classifier is not
called for ``open_seconds``. It then lets exactly one call through as a probe: a success closes
the breaker, a failure opens it for another full period. It reads time from the ``Clock`` seam,
so tests move time without waiting.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from threading import Lock

from ..clock import Clock


class CircuitBreaker:
    def __init__(self, clock: Clock, *, failure_threshold: int = 3, open_seconds: float = 60.0):
        self._clock = clock
        self._threshold = failure_threshold
        self._open_for = timedelta(seconds=open_seconds)
        self._lock = Lock()
        self._failures = 0
        self._opened_at: datetime | None = None
        self._probing = False

    def allow(self) -> bool:
        """May the classifier be called now? Claims the probe when the open period is over."""
        with self._lock:
            if self._opened_at is None:
                return True
            if self._probing or self._clock.now() - self._opened_at < self._open_for:
                return False
            self._probing = True
            return True

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None
            self._probing = False

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._probing or self._failures >= self._threshold:
                self._opened_at = self._clock.now()
                self._probing = False
