"""In-process counters, timed events and observations for monitoring (plan section 13).

Everything here is a name and a number: no message text, no names, no phones. Events keep their
time so an alert can ask "how many in the last hour"; the clock is injectable so tests never wait.
"""

import logging
from collections import Counter, deque
from collections.abc import Callable
from datetime import UTC, datetime
from threading import Lock

log = logging.getLogger("app.alerts")

KEEP_S = 24 * 3600  # events older than a day are dropped
KEEP_OBSERVATIONS = 2000  # most recent values kept per observed series


class Metrics:
    def __init__(self, now: Callable[[], datetime] | None = None) -> None:
        self._now = now or (lambda: datetime.now(UTC))
        self._counts: Counter[str] = Counter()
        self._events: dict[str, deque[tuple[datetime, int]]] = {}
        self._observed: dict[str, deque[float]] = {}
        self._listeners: list[Callable[[str], None]] = []
        self._lock = Lock()

    def subscribe(self, listener: Callable[[str], None]) -> None:
        """Call ``listener(name)`` after every ``inc``. Used by the alert rules."""
        self._listeners.append(listener)

    def inc(self, name: str, amount: int = 1) -> None:
        now = self._now()
        with self._lock:
            self._counts[name] += amount
            events = self._events.setdefault(name, deque())
            events.append((now, amount))
            while events and (now - events[0][0]).total_seconds() > KEEP_S:
                events.popleft()
        for listener in list(self._listeners):
            try:
                listener(name)
            except Exception as exc:
                log.error("metric_listener_failed error=%s", type(exc).__name__)

    def get(self, name: str) -> int:
        with self._lock:
            return self._counts[name]

    def count_since(self, name: str, window_s: float) -> int:
        now = self._now()
        with self._lock:
            return sum(
                n for at, n in self._events.get(name, ()) if (now - at).total_seconds() <= window_s
            )

    def observe(self, name: str, value: float) -> None:
        with self._lock:
            self._observed.setdefault(name, deque(maxlen=KEEP_OBSERVATIONS)).append(float(value))

    def summary(self, name: str) -> dict[str, float]:
        with self._lock:
            values = sorted(self._observed.get(name, ()))
        if not values:
            return {"count": 0, "avg": 0.0, "p95": 0.0}
        p95 = values[min(len(values) - 1, int(len(values) * 0.95))]
        return {"count": len(values), "avg": round(sum(values) / len(values), 3), "p95": p95}

    def snapshot(self) -> dict[str, dict]:
        with self._lock:
            counts = dict(self._counts)
            names = list(self._observed)
        return {"counts": counts, "observations": {n: self.summary(n) for n in names}}
