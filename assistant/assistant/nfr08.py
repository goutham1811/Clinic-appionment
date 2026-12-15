"""NFR-08 timing harness: first patient message to confirmed result (plan Appendix A, NFR-08).

A booking, a reschedule and a cancel must each finish in under 2 minutes, counted from the first
patient message to the confirmed result. The patient's typing time is not counted: it is the
patient, not the system, and a scripted patient has none. This module is the part a live run
reuses. It holds no model, no backend and no clock of its own choosing:

- ``JourneyTimer`` adds up only the timed steps (a message sent until its reply is complete, a
  Confirm press until the result). Time between steps (typing, reading) is never added.
- ``run_journey`` plays one simulated patient through a ``Driver``: type, send, read, click.
- ``format_report`` prints the report. A scripted run and a live run print the same format and
  differ only in the ``model`` label.

The scripted run lives in ``tests/nfr08_scripted.py``. A live run supplies a ``Driver`` that
talks to the real assistant and passes ``model="live"``. Synthetic data only: the report holds
counts and timings, never message text.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Literal, Protocol

TARGET_SECONDS = 120.0  # NFR-08: each journey under 2 minutes
TYPING_CHARS_PER_SECOND = 5.0  # the scripted patient's typing speed, for the excluded column

StepKind = Literal["turn", "click"]


@dataclass(frozen=True)
class Say:
    """The patient types and sends a message."""

    message: str


@dataclass(frozen=True)
class Confirm:
    """The patient presses Confirm on the card the last reply showed."""


Step = Say | Confirm


@dataclass(frozen=True)
class Budget:
    """How many typed messages and button presses a journey may take."""

    max_turns: int
    max_clicks: int
    max_seconds: float = TARGET_SECONDS


@dataclass(frozen=True)
class Journey:
    name: str  # booking, reschedule or cancel
    steps: tuple[Step, ...]
    budget: Budget


@dataclass(frozen=True)
class TurnOutcome:
    reply: str
    pending_id: str | None  # the id of the card the reply showed, if any


@dataclass(frozen=True)
class ConfirmOutcome:
    confirmed: bool
    message: str


class Driver(Protocol):
    """What a journey talks to: the scripted assistant in CI, the real one in a live run."""

    def send(self, message: str) -> TurnOutcome: ...

    def confirm(self, pending_id: str) -> ConfirmOutcome: ...


@dataclass
class JourneyResult:
    name: str
    turns: int
    clicks: int
    elapsed_s: float  # timed steps only
    typing_excluded_s: float
    confirmed: bool
    budget: Budget

    @property
    def problems(self) -> list[str]:
        found = []
        if not self.confirmed:
            found.append("not confirmed")
        if self.turns > self.budget.max_turns:
            found.append(f"turns {self.turns} > {self.budget.max_turns}")
        if self.clicks > self.budget.max_clicks:
            found.append(f"clicks {self.clicks} > {self.budget.max_clicks}")
        if self.elapsed_s >= self.budget.max_seconds:
            found.append(f"elapsed {self.elapsed_s:.1f}s >= {self.budget.max_seconds:.0f}s")
        return found

    @property
    def passed(self) -> bool:
        return not self.problems


@dataclass
class JourneyTimer:
    """Adds up timed steps. ``now`` is injectable so tests control time."""

    now: Callable[[], float] = time.perf_counter
    elapsed_s: float = 0.0
    turns: int = 0
    clicks: int = 0
    typing_excluded_s: float = 0.0
    _open: bool = field(default=False, repr=False)

    @contextmanager
    def step(self, kind: StepKind) -> Iterator[None]:
        if self._open:
            raise RuntimeError("steps do not overlap")
        self._open = True
        started = self.now()
        try:
            yield
        finally:
            self.elapsed_s += self.now() - started
            self._open = False
            if kind == "turn":
                self.turns += 1
            else:
                self.clicks += 1

    def exclude(self, seconds: float) -> None:
        """Note time the patient spent typing. It is reported, never added to ``elapsed_s``."""
        self.typing_excluded_s += seconds


def typing_seconds(message: str, chars_per_second: float = TYPING_CHARS_PER_SECOND) -> float:
    return len(message) / chars_per_second


def run_journey(
    journey: Journey,
    driver: Driver,
    *,
    now: Callable[[], float] = time.perf_counter,
    pause: Callable[[float], None] | None = None,
) -> JourneyResult:
    """Play the patient. ``pause`` is how a live run waits out typing time (outside the timer)."""
    timer = JourneyTimer(now=now)
    pending_id: str | None = None
    confirmed = False
    for step in journey.steps:
        if isinstance(step, Say):
            typing = typing_seconds(step.message)
            timer.exclude(typing)
            if pause is not None:
                pause(typing)  # not timed: the timer starts when the message is sent
            with timer.step("turn"):
                outcome = driver.send(step.message)
            pending_id = outcome.pending_id
        else:
            if pending_id is None:
                break  # nothing to confirm: the journey ends unconfirmed
            with timer.step("click"):
                result = driver.confirm(pending_id)
            confirmed = result.confirmed
            pending_id = None
    return JourneyResult(
        name=journey.name,
        turns=timer.turns,
        clicks=timer.clicks,
        elapsed_s=timer.elapsed_s,
        typing_excluded_s=timer.typing_excluded_s,
        confirmed=confirmed,
        budget=journey.budget,
    )


def format_report(results: list[JourneyResult], *, model: str) -> str:
    """The report. Same columns for a scripted and a live run; only ``model`` differs."""
    target = results[0].budget.max_seconds if results else TARGET_SECONDS
    lines = [
        f"NFR-08 report (model={model}, target < {target:.0f}s, typing time excluded)",
        f"{'journey':<12}{'turns':>6}{'clicks':>7}{'elapsed_s':>11}{'typing_excl_s':>15}  verdict",
    ]
    for r in results:
        verdict = "PASS" if r.passed else "FAIL: " + "; ".join(r.problems)
        lines.append(
            f"{r.name:<12}{r.turns:>6}{r.clicks:>7}{r.elapsed_s:>11.3f}"
            f"{r.typing_excluded_s:>15.1f}  {verdict}"
        )
    lines.append("overall: " + ("PASS" if all(r.passed for r in results) else "FAIL"))
    return "\n".join(lines)
