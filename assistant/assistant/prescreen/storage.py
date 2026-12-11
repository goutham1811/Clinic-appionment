"""The storage seam for the pre-screen's runtime state (issue #118, plan 8.2, D42, D50).

Three things have to agree between API workers and survive a worker restart: the circuit breaker,
the list of sessions that already saw the full emergency card, and the classifier outage record.
This package holds no Redis or database code. The backend implements ``PrescreenStorage`` (Redis
for live state, PostgreSQL for outage records) and hands it to ``PreScreen``.

Rules every implementation and caller keeps:

- Only hashed session ids, counts, times and the card kind cross this seam. Never message text.
- A storage call may raise. ``FallbackStorage`` catches that and uses in-process memory, so a
  storage failure never blocks or delays a patient's message. When the shared list cannot be
  read, ``first_unscreened`` answers True: the full card shows every time, never the reminder.
- Implementations give every call a short fixed timeout. ``FallbackStorage`` then skips them for
  ``retry_after_s``, so a slow store costs one timeout, not one per message.
- The breaker's read-modify-write is not atomic across workers. A race can open or close it one
  failure early or late; the classifier is bounded by its own timeout, so that stays safe.
"""

from __future__ import annotations

import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from threading import Lock
from typing import Protocol

log = logging.getLogger("assistant.prescreen")

DEFAULT_SESSION_CAP = 10_000


@dataclass(frozen=True)
class BreakerState:
    failures: int = 0
    opened_at: datetime | None = None
    probing: bool = False


class PrescreenStorage(Protocol):
    # --- circuit breaker
    def breaker_state(self) -> BreakerState: ...

    def save_breaker_state(self, state: BreakerState) -> None: ...

    def claim_probe(self, open_seconds: float) -> bool:
        """Atomically claim the one probe call. True for exactly one caller per open period."""
        ...

    # --- sessions that already saw the full card
    def first_unscreened(self, session_hash: str) -> bool:
        """Record the session. True when this is its first unscreened message (full card)."""
        ...

    # --- classifier outage record
    def open_outage(self, now: datetime) -> bool | None:
        """True if this call opened the outage, False if one was already open, None if unknown."""
        ...

    def close_outage(self, now: datetime) -> None: ...

    def outage_id(self, now: datetime) -> str:
        """A content-free label shared by every process in one outage.

        ``local:`` marks one that is not."""
        ...

    def add_unscreened(self, session_hash: str, now: datetime, card: str) -> None: ...

    def affected_sessions(self) -> list[str]: ...


class InMemoryStorage:
    """Per-process state. The default, and what ``FallbackStorage`` falls back to.

    Holds the affected-session list (capped) and whether an outage is open, so the alert fires
    once per outage in this process.
    """

    def __init__(self, session_cap: int = DEFAULT_SESSION_CAP) -> None:
        self._lock = Lock()
        self._cap = session_cap
        self._breaker = BreakerState()
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._affected: OrderedDict[str, None] = OrderedDict()
        self._outage_open = False
        self._outage_label: str | None = None

    def breaker_state(self) -> BreakerState:
        with self._lock:
            return self._breaker

    def save_breaker_state(self, state: BreakerState) -> None:
        with self._lock:
            self._breaker = state

    def claim_probe(self, open_seconds: float) -> bool:
        with self._lock:
            if self._breaker.probing:
                return False
            self._breaker = BreakerState(
                self._breaker.failures, self._breaker.opened_at, probing=True
            )
            return True

    def first_unscreened(self, session_hash: str) -> bool:
        with self._lock:
            first = session_hash not in self._seen
            self._seen[session_hash] = None
            self._seen.move_to_end(session_hash)
            while len(self._seen) > self._cap:
                self._seen.popitem(last=False)  # oldest out: it sees the full card again
            return first

    def open_outage(self, now: datetime) -> bool | None:
        with self._lock:
            opened = not self._outage_open
            self._outage_open = True
            if opened:
                self._outage_label = None
            return opened

    def close_outage(self, now: datetime) -> None:
        with self._lock:
            self._outage_open = False

    def outage_id(self, now: datetime) -> str:
        with self._lock:
            if self._outage_label is None:
                self._outage_label = f"local:{int(now.timestamp() * 1000)}"
            return self._outage_label

    def add_unscreened(self, session_hash: str, now: datetime, card: str) -> None:
        with self._lock:
            self._affected[session_hash] = None
            self._affected.move_to_end(session_hash)
            while len(self._affected) > self._cap:
                self._affected.popitem(last=False)

    def affected_sessions(self) -> list[str]:
        with self._lock:
            return list(self._affected)


class FallbackStorage:
    """Shared storage first, in-process memory when it fails. Never raises.

    Writes always reach the local copy too, so it is current when the shared store drops out.
    """

    def __init__(
        self,
        primary: PrescreenStorage,
        local: PrescreenStorage | None = None,
        *,
        retry_after_s: float = 5.0,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._primary = primary
        self.local = local or InMemoryStorage()
        self._retry_after_s = retry_after_s
        self._monotonic = monotonic
        self._skip_until = 0.0

    def _try(self, name: str, *args):
        """Call the shared store. ``(True, value)``, or ``(False, None)`` when it is unavailable."""
        if self._monotonic() < self._skip_until:
            return False, None
        try:
            return True, getattr(self._primary, name)(*args)
        except Exception as exc:  # noqa: BLE001  (any storage failure falls back)
            self._skip_until = self._monotonic() + self._retry_after_s
            log.warning("prescreen storage unavailable: %s", type(exc).__name__)
            return False, None

    def _always(self, name: str, *args):
        """Outage calls are never skipped: the store keeps its outage record apart from Redis."""
        try:
            return True, getattr(self._primary, name)(*args)
        except Exception as exc:  # noqa: BLE001
            log.warning("prescreen storage unavailable: %s", type(exc).__name__)
            return False, None

    def breaker_state(self) -> BreakerState:
        ok, state = self._try("breaker_state")
        return state if ok else self.local.breaker_state()

    def save_breaker_state(self, state: BreakerState) -> None:
        self.local.save_breaker_state(state)
        self._try("save_breaker_state", state)

    def claim_probe(self, open_seconds: float) -> bool:
        ok, claimed = self._try("claim_probe", open_seconds)
        return claimed if ok else self.local.claim_probe(open_seconds)

    def first_unscreened(self, session_hash: str) -> bool:
        self.local.first_unscreened(session_hash)
        ok, first = self._try("first_unscreened", session_hash)
        return first if ok else True  # the list cannot be read: full card, every time

    def open_outage(self, now: datetime) -> bool | None:
        local_opened = self.local.open_outage(now)
        ok, opened = self._always("open_outage", now)
        return opened if ok and opened is not None else local_opened

    def close_outage(self, now: datetime) -> None:
        self.local.close_outage(now)
        self._always("close_outage", now)

    def outage_id(self, now: datetime) -> str:
        ok, label = self._try("outage_id", now)
        return label if ok else self.local.outage_id(now)

    def add_unscreened(self, session_hash: str, now: datetime, card: str) -> None:
        self.local.add_unscreened(session_hash, now, card)
        self._always("add_unscreened", session_hash, now, card)

    def affected_sessions(self) -> list[str]:
        ok, sessions = self._try("affected_sessions")
        return sessions if ok else self.local.affected_sessions()
