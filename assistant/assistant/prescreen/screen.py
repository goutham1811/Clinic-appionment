"""The urgent pre-screen: stage 1 keywords, stage 2 classifier (plan 4.2, 8.2, D42, D50).

``PreScreen.screen`` runs on every inbound message, whoever sent it and whatever else is going
on (anonymous, handoff open). Its contract:

- A stage 1 hit is urgent. The classifier is never asked, so a classifier outage cannot touch it.
- A message that is clearly a booking utterance skips the classifier.
- Anything else goes to the classifier under a hard timeout and a circuit breaker. A "yes" is
  urgent. A "no" lets routing continue.
- If the classifier times out, errors or is skipped by an open breaker, the message goes out
  *unscreened*: emergency guidance is shown (the full card on the session's first unscreened
  message, a one-line reminder after), routing continues, no ticket is made and the thread is not
  locked. An alert is raised once per outage and every unscreened message is written to the
  outage record.

What happens after an urgent result (ticket, releasing holds, the counter) belongs to the urgent
flow; this module only decides and reports.
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from threading import Thread
from typing import Literal

from ..clock import Clock
from .breaker import CircuitBreaker
from .classifier import UrgencyClassifier
from .guidance import BranchContact, emergency_card, unscreened_reminder
from .keywords import is_clear_booking, keyword_hit
from .outage import Alerts, OutageLog
from .storage import FallbackStorage, InMemoryStorage, PrescreenStorage

Stage = Literal["keyword", "classifier"]
Card = Literal["full", "reminder"]


@dataclass(frozen=True)
class PrescreenConfig:
    classifier_timeout_s: float = 2.0  # D50
    breaker_failures: int = 3  # D50
    breaker_open_s: float = 60.0  # D50

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> PrescreenConfig:
        env = os.environ if environ is None else environ
        defaults = cls()
        return cls(
            classifier_timeout_s=float(
                env.get("PRESCREEN_CLASSIFIER_TIMEOUT_S", defaults.classifier_timeout_s)
            ),
            breaker_failures=int(env.get("PRESCREEN_BREAKER_FAILURES", defaults.breaker_failures)),
            breaker_open_s=float(env.get("PRESCREEN_BREAKER_OPEN_S", defaults.breaker_open_s)),
        )


@dataclass(frozen=True)
class PrescreenResult:
    urgent: bool  # the urgent flow starts and the orchestrator is not asked to route
    stage: Stage | None  # which stage fired, when urgent
    rule: str | None  # the stage 1 rule that fired, never the text
    unscreened: bool  # the classifier could not run: guidance shown, routing continues
    card: Card | None  # which emergency text the patient is shown
    notice: str | None  # that text, server-authored
    classifier_called: bool
    latency_s: float  # the whole pre-screen for this message
    classifier_latency_s: float | None  # the classifier call alone, when it was made


class ClassifierTimeout(Exception):
    pass


def call_with_timeout(call: Callable[[], bool], timeout_s: float) -> bool:
    """Run ``call`` and give up after ``timeout_s``. A call that overruns is abandoned: its thread
    is a daemon, and the breaker stops a run of them piling up."""
    outcome: list[bool | BaseException] = []

    def target() -> None:
        try:
            outcome.append(call())
        except BaseException as error:  # noqa: BLE001  (handed to the caller below)
            outcome.append(error)

    thread = Thread(target=target, name="urgent-classifier", daemon=True)
    thread.start()
    thread.join(timeout_s)
    if not outcome:
        raise ClassifierTimeout(f"no verdict within {timeout_s} s")
    if isinstance(outcome[0], BaseException):
        raise outcome[0]
    return outcome[0]


def default_hash_session(session_id: str) -> str:
    """Session ids are random server-issued tokens, so a plain hash hides them (log hygiene)."""
    return hashlib.sha256(session_id.encode()).hexdigest()[:16]


class PreScreen:
    def __init__(
        self,
        classifier: UrgencyClassifier,
        clock: Clock,
        branches: list[BranchContact],
        *,
        config: PrescreenConfig = PrescreenConfig(),  # noqa: B008  (frozen dataclass)
        alerts: Alerts | None = None,
        hash_session: Callable[[str], str] = default_hash_session,
        timer: Callable[[], float] = time.perf_counter,
        storage: PrescreenStorage | None = None,
    ):
        self._classifier = classifier
        self._clock = clock
        self._branches = branches
        self._config = config
        self._hash_session = hash_session
        self._timer = timer
        # Shared state (breaker, who saw the full card, the outage record) lives in ``storage``.
        # A storage failure falls back to this process's memory and never reaches the patient.
        self._storage: PrescreenStorage = (
            storage
            if isinstance(storage, FallbackStorage)
            else FallbackStorage(storage)
            if storage is not None
            else InMemoryStorage()
        )
        self._breaker = CircuitBreaker(
            clock,
            failure_threshold=config.breaker_failures,
            open_seconds=config.breaker_open_s,
            storage=self._storage,
        )
        self.outages = OutageLog(alerts, self._storage)

    def screen(
        self, text: str, *, session_id: str, branch_id: str | None = None
    ) -> PrescreenResult:
        started = self._timer()

        def finish(**fields) -> PrescreenResult:
            fields.setdefault("classifier_latency_s", None)
            return PrescreenResult(latency_s=self._timer() - started, **fields)

        rule = keyword_hit(text)
        if rule is not None:
            return finish(
                urgent=True, stage="keyword", rule=rule, unscreened=False, card="full",
                notice=emergency_card(self._branches, branch_id), classifier_called=False,
            )  # fmt: skip
        if is_clear_booking(text):  # nothing to screen, nothing to flag
            return finish(
                urgent=False, stage=None, rule=None, unscreened=False, card=None, notice=None,
                classifier_called=False,
            )  # fmt: skip
        if not self._breaker.allow():  # open: the classifier is not called
            return self._unscreened(finish, session_id, branch_id, classifier_called=False)

        called = self._timer()
        try:
            urgent = call_with_timeout(
                lambda: self._classifier.is_urgent(text), self._config.classifier_timeout_s
            )
        except Exception:  # noqa: BLE001  (timeout, transport, malformed reply: all fail safe)
            classifier_latency = self._timer() - called
            self._breaker.record_failure()
            self.outages.failure(self._clock.now())
            return self._unscreened(
                finish, session_id, branch_id, classifier_called=True,
                classifier_latency_s=classifier_latency,
            )  # fmt: skip
        classifier_latency = self._timer() - called
        self._breaker.record_success()
        self.outages.recovered(self._clock.now())
        if urgent:
            return finish(
                urgent=True, stage="classifier", rule=None, unscreened=False, card="full",
                notice=emergency_card(self._branches, branch_id), classifier_called=True,
                classifier_latency_s=classifier_latency,
            )  # fmt: skip
        return finish(
            urgent=False, stage=None, rule=None, unscreened=False, card=None, notice=None,
            classifier_called=True, classifier_latency_s=classifier_latency,
        )  # fmt: skip

    def _unscreened(
        self,
        finish,
        session_id: str,
        branch_id: str | None,
        *,
        classifier_called: bool,
        classifier_latency_s: float | None = None,
    ) -> PrescreenResult:
        """Fail safe: guidance shown, routing continues, the message flagged in the outage log."""
        session_hash = self._hash_session(session_id)
        first = self._storage.first_unscreened(session_hash)
        card: Card = "full" if first else "reminder"
        notice = (
            emergency_card(self._branches, branch_id)
            if first
            else unscreened_reminder(self._branches, branch_id)
        )
        self.outages.unscreened(session_hash, self._clock.now(), card)
        return finish(
            urgent=False, stage=None, rule=None, unscreened=True, card=card, notice=notice,
            classifier_called=classifier_called, classifier_latency_s=classifier_latency_s,
        )  # fmt: skip
