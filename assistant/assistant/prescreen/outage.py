"""Alerts and the classifier outage record (plan 13, D42, D50).

An outage opens at the first classifier failure and closes at the next success. Each message
that went out unscreened during it is flagged in the record so ops can list the affected sessions
after recovery. The record is content-free: a hashed session id, a time and which card was shown.
Never the message text.

The record kept here is this process's own view. The shared view goes through ``storage``
(issue #118): the backend counts the messages and stores the outage row in PostgreSQL, and keeps
the capped list of affected hashed sessions in Redis. ``summary`` is the shape the dashboard reads.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from threading import Lock
from typing import Protocol

from .storage import InMemoryStorage, PrescreenStorage

log = logging.getLogger("assistant.prescreen")

OUTAGE_ALERT = "urgent_classifier_outage"


class Alerts(Protocol):
    def raise_alert(self, name: str) -> None: ...


class LogAlerts:
    """Default: a warning in the log. The name carries no patient data."""

    def raise_alert(self, name: str) -> None:
        log.warning("alert raised: %s", name)


class RecordingAlerts:
    """Keeps the alerts raised, for tests."""

    def __init__(self) -> None:
        self.names: list[str] = []

    def raise_alert(self, name: str) -> None:
        self.names.append(name)


@dataclass(frozen=True)
class UnscreenedMessage:
    session_hash: str
    at: datetime
    card: str  # "full" or "reminder": what the patient was shown instead


@dataclass
class Outage:
    started_at: datetime
    ended_at: datetime | None = None
    unscreened: list[UnscreenedMessage] = field(default_factory=list)

    @property
    def affected_sessions(self) -> list[str]:
        return list(dict.fromkeys(message.session_hash for message in self.unscreened))


class OutageLog:
    def __init__(
        self, alerts: Alerts | None = None, storage: PrescreenStorage | None = None
    ) -> None:
        self._alerts = alerts or LogAlerts()
        self._storage = storage or InMemoryStorage()
        self._lock = Lock()
        self.outages: list[Outage] = []

    @property
    def _current(self) -> Outage | None:
        return self.outages[-1] if self.outages and self.outages[-1].ended_at is None else None

    def failure(self, now: datetime) -> None:
        """A classifier call failed. The first failure of a streak opens an outage and alerts."""
        with self._lock:
            opened_here = self._current is None
            if opened_here:
                self.outages.append(Outage(started_at=now))
        # Every worker sees its own first failure; the shared store says whether the outage is new
        # to the fleet, so the alert goes out once. Unknown (storage down): this worker decides.
        opened_shared = self._storage.open_outage(now)
        if opened_shared if opened_shared is not None else opened_here:
            self._alerts.raise_alert(OUTAGE_ALERT)

    def recovered(self, now: datetime) -> None:
        with self._lock:
            if self._current is not None:
                self._current.ended_at = now
        self._storage.close_outage(now)

    def unscreened(self, session_hash: str, now: datetime, card: str) -> None:
        with self._lock:
            if self._current is not None:
                self._current.unscreened.append(UnscreenedMessage(session_hash, now, card))
        self._storage.add_unscreened(session_hash, now, card)

    def summary(self, now: datetime) -> dict[str, object]:
        """Outage count and total duration in seconds, an open outage counted up to ``now``."""
        with self._lock:
            total = sum(((o.ended_at or now) - o.started_at).total_seconds() for o in self.outages)
            return {
                "outage_count": len(self.outages),
                "total_duration_s": total,
                "open": self._current is not None,
            }
