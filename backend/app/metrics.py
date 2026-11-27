"""In-process counters for monitoring (plan section 13).

A deliberately small stand-in: the monitoring slice decides how these are exported. Counters
carry no patient data, only event names.
"""

from collections import Counter
from threading import Lock


class Metrics:
    def __init__(self) -> None:
        self._counts: Counter[str] = Counter()
        self._lock = Lock()

    def inc(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counts[name] += amount

    def get(self, name: str) -> int:
        with self._lock:
            return self._counts[name]
