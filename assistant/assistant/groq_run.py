"""Planning, daily budgets and the resumable checkpoint of a Groq spike run (issue #91).

Groq's free tier allows 200,000 tokens a day for the model, and the spike needs more than that
in one go. So a Groq run is a list of *units* (one routing case, or one paired conversation
repeat) that is worked through under a daily token and request budget. When the budget is
reached, or the server says a daily quota is spent, the run stops cleanly with its progress in a
checkpoint file and the next invocation resumes where it stopped. The final report merges every
day.

The checkpoint holds ids and numbers only: no prompt, no reply, no message text, no key. It is
written atomically after each unit and lives outside the repository (``--state-dir``).
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import groq
from .baseline import BaselineConversation, run_single_turn
from .clock import FakeClock
from .model import ModelCallFailed, ModelReply, ModelRequest
from .runtime import Session, route_message
from .stub_backend import StubBackend

EXIT_QUOTA_STOP = 4
DEFAULT_DAILY_TOKEN_BUDGET = 160_000  # under the account's 200,000 a day
DEFAULT_DAILY_REQUEST_BUDGET = 800  # under the account's 1,000 a day
ASSUMED_OUTPUT_TOKENS = 250  # per request, at low reasoning effort: an estimate, not a measurement
DEFAULT_STATE_DIR = Path("~/.local/state/clinic-spike/groq").expanduser()
CHECKPOINT_NAME = "checkpoint.json"
MEASURE_NAME = "measure.json"
PHASES = ("routing", "paired", "all")
REPO_ROOT = Path(__file__).resolve().parents[2]
COUNT_KEYS = (
    "requests",
    "retries",
    "failed",
    "timeouts",
    "timed_out_turns",
    "timeout_wait_s",
    "backoff_s",
    "tokens",
)


class StateDirInRepo(ValueError):
    """The checkpoint directory is inside the repository, where it could be committed."""


def check_state_dir(path: Path) -> Path:
    resolved = path.expanduser().resolve()
    if resolved == REPO_ROOT or REPO_ROOT in resolved.parents:
        raise StateDirInRepo(
            f"--state-dir {path} is inside the repository. Use a directory outside it, "
            f"such as {DEFAULT_STATE_DIR}."
        )
    return resolved


# ------------------------------------------------------------------------------------ units


@dataclass(frozen=True)
class Unit:
    kind: str  # "routing" or "paired"
    ident: str  # a case id, or "<scenario>-<repeat>"
    requests: int  # estimated
    tokens: int  # estimated


@dataclass(frozen=True)
class Sizes:
    """Estimated prompt tokens of the two first requests, and which prompt each came from."""

    routing: int
    single: int

    def over(self, limit: int) -> list[str]:
        return [
            f"{name} (about {size} tokens plus the output cap)"
            for name, size in (
                ("the orchestrator routing prompt and its tool set", self.routing),
                ("the single-agent baseline prompt and its tool set", self.single),
            )
            if size >= limit
        ]


class _Captured(ModelCallFailed):
    pass


class _Capture:
    """A model that keeps the first request it is asked and stops there. Nothing is sent."""

    def __init__(self) -> None:
        self.request: ModelRequest | None = None

    def create(self, request: ModelRequest) -> ModelReply:
        self.request = request
        raise _Captured("captured", attempts=0)


def measure_sizes(session_for: Callable[[Any], Session], first_case: Any, now_label: str) -> Sizes:
    """Size the orchestrator's routing request and the baseline's first request, offline."""
    from .spike import SPIKE_NOW

    def prompt_tokens(request: ModelRequest | None) -> int:
        assert request is not None, "no request was captured"
        return groq.estimate_tokens(request.system, request.tools, request.messages)

    routing = _Capture()
    try:
        route_message(
            model=routing,
            session=session_for(first_case),
            message=first_case.message,
            now_label=now_label,
        )
    except _Captured:
        pass
    single = _Capture()
    try:
        run_single_turn(
            model=single,
            backend=StubBackend(FakeClock(SPIKE_NOW)),
            session=Session("sizing", authenticated=True),
            message="Hello",
            conversation=BaselineConversation(),
        )
    except _Captured:
        pass
    return Sizes(prompt_tokens(routing.request), prompt_tokens(single.request))


@dataclass(frozen=True)
class PerCall:
    """Tokens per request used to size the plan, and whether they were measured or estimated."""

    routing: int
    paired: int
    source: str  # "measured" (from a saved measure file) or "estimated" (from the prompt sizes)


def estimated_per_call(sizes: Sizes) -> PerCall:
    return PerCall(
        sizes.routing + ASSUMED_OUTPUT_TOKENS,
        max(sizes.routing, sizes.single) + ASSUMED_OUTPUT_TOKENS,
        "estimated",
    )


def save_measure(path: Path, data: dict[str, Any]) -> None:
    """Write numbers only (no prompt, no reply, no key) to the measure file, atomically."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".measure-")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(json.dumps(data, indent=1, sort_keys=True))
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class MeasureUnusable(ValueError):
    """The measure file exists but does not hold the two per-call numbers."""


def load_measure(path: Path, model: str) -> PerCall | None:
    """The measured tokens per call from a ``--measure`` run, or None when there is no file.

    A file measured on another model is refused: its numbers would size the wrong plan."""
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text())
        routing, paired = int(raw["routing_tokens_per_call"]), int(raw["paired_tokens_per_call"])
        measured_model = raw["model"]
    except (OSError, ValueError, KeyError, TypeError):
        raise MeasureUnusable(
            f"The measure file {path} cannot be read. Run --measure again, or move it aside."
        ) from None
    if measured_model != model or routing <= 0 or paired <= 0:
        raise MeasureUnusable(
            f"The measure file {path} was made for {measured_model}, not {model}, or holds "
            "no usable numbers. Run --measure again, or move it aside."
        )
    return PerCall(routing, paired, "measured")


def plan_units(
    cases: Sequence[Any],
    scenarios: Sequence[Sequence[str]],
    repeats: int,
    phase: str,
    per_call: PerCall,
    multi_calls: int,
    single_calls: int,
) -> list[Unit]:
    """Every unit of work with an estimate, routing first and then paired: one request per
    routing case; for a paired conversation repeat, the calls both designs make per turn.
    ``phase`` keeps only the routing units, only the paired ones, or both."""
    units: list[Unit] = []
    if phase in ("routing", "all"):
        units += [Unit("routing", case.id, 1, per_call.routing) for case in cases]
    if phase in ("paired", "all"):
        for repeat in range(repeats):
            for index, scenario in enumerate(scenarios):
                calls = len(scenario) * (multi_calls + single_calls)
                units.append(Unit("paired", f"{index}-{repeat}", calls, calls * per_call.paired))
    return units


def pack_batches(units: Sequence[Unit], token_budget: int, request_budget: int) -> list[list[Unit]]:
    """Fill each day with whole units, in order, until the next one would pass a daily budget."""
    batches: list[list[Unit]] = []
    tokens = requests = 0
    for unit in units:
        if batches and (
            tokens + unit.tokens > token_budget or requests + unit.requests > request_budget
        ):
            batches.append([])
            tokens = requests = 0
        if not batches:
            batches.append([])
        batches[-1].append(unit)
        tokens += unit.tokens
        requests += unit.requests
    return batches


def format_plan(
    *,
    model: str,
    units: Sequence[Unit],
    done: int,
    token_budget: int,
    request_budget: int,
    per_call: PerCall | None = None,
    limits: bool = True,
) -> list[str]:
    requests = sum(u.requests for u in units)
    tokens = sum(u.tokens for u in units)
    batches = pack_batches(units, token_budget, request_budget)
    lines = [
        f"Model: {model}. Expected: about {requests} requests and about {tokens} tokens "
        "(estimates from the prompt sizes; the real count is only known after the run).",
        f"Account limits: {groq.LIMIT_RPM} requests/min, {groq.LIMIT_RPD} requests/day, "
        f"{groq.LIMIT_TPM} tokens/min, {groq.LIMIT_TPD} tokens/day. This run's daily budget: "
        f"{token_budget} tokens and {request_budget} requests.",
        f"That is about {math.ceil(tokens / groq.LIMIT_TPD) if tokens else 0} day(s) against "
        f"{groq.LIMIT_TPD} tokens a day, and {len(batches)} daily batch(es) under the budget.",
    ]
    if not limits:
        lines = [
            lines[0],
            "No daily budget applies: the free credits are the limit, and the run stops "
            "cleanly (resumable) if they run out.",
        ]
    if per_call is not None:
        lines.insert(
            1,
            f"Tokens per call ({per_call.source}): {per_call.routing} for a routing call, "
            f"{per_call.paired} for a paired-turn call. Expected total: {tokens} tokens in "
            f"{len(batches)} daily batch(es)"
            + (f" against the {token_budget} daily budget" if limits else "")
            + ("." if per_call.source == "measured" else " (run --measure for real numbers)."),
        )
    if done:
        lines.append(f"Resuming: {done} unit(s) were done on an earlier day and are skipped.")
    for number, batch in enumerate(batches, 1):
        lines.append(
            f"  Batch {number}: {len(batch)} unit(s), about {sum(u.requests for u in batch)} "
            f"requests, about {sum(u.tokens for u in batch)} tokens."
        )
    return lines


# --------------------------------------------------------------------------------- checkpoint


class CheckpointMismatch(ValueError):
    """The checkpoint was made for a different run (model, repeats or scope)."""


@dataclass
class Checkpoint:
    path: Path
    meta: dict[str, Any]
    routing: dict[str, dict[str, Any]] = field(default_factory=dict)
    paired: dict[str, dict[str, Any]] = field(default_factory=dict)
    days: dict[str, dict[str, float]] = field(default_factory=dict)

    @classmethod
    def open(cls, state_dir: Path, meta: dict[str, Any]) -> Checkpoint:
        path = state_dir / CHECKPOINT_NAME
        if not path.exists():
            return cls(path, meta)
        try:
            raw = json.loads(path.read_text())
            saved = raw["meta"]
            checkpoint = cls(path, saved, raw["routing"], raw["paired"], raw["days"])
        except (OSError, ValueError, KeyError, TypeError):
            raise CheckpointMismatch(
                f"The checkpoint {path} cannot be read. Move it aside to start over."
            ) from None
        if saved != meta:
            raise CheckpointMismatch(
                f"The checkpoint {path} was made for a different run ({_describe(saved)}), not "
                f"this one ({_describe(meta)}). Use another --state-dir or move it aside."
            )
        return checkpoint

    def done(self, unit: Unit) -> bool:
        return unit.ident in (self.routing if unit.kind == "routing" else self.paired)

    def day(self, date: str) -> dict[str, float]:
        return self.days.get(date, {key: 0 for key in COUNT_KEYS})

    def save(self) -> None:
        """Write atomically: a stop at any moment leaves the old or the new file, never half."""
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        payload = json.dumps(
            {
                "meta": self.meta,
                "routing": self.routing,
                "paired": self.paired,
                "days": self.days,
            },
            indent=1,
            sort_keys=True,
        )
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".checkpoint-")
        try:
            with os.fdopen(fd, "w") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def totals(self) -> dict[str, float]:
        return {key: sum(day.get(key, 0) for day in self.days.values()) for key in COUNT_KEYS}


def _describe(meta: dict[str, Any]) -> str:
    return ", ".join(f"{key} {meta[key]}" for key in sorted(meta))


# ------------------------------------------------------------------------------------ the run


@dataclass(frozen=True)
class Stop:
    """Why a run ended before every unit was done."""

    reason: str  # "budget_tokens", "budget_requests", "quota" or "time_limit"
    remaining_units: int
    remaining_requests: int
    remaining_tokens: int
    resets: str


def reset_text(reset_s: float | None, now: datetime) -> str:
    if reset_s is not None:
        at = now + timedelta(seconds=reset_s)
        return f"in {reset_s:.0f} s, about {at:%Y-%m-%d %H:%M} UTC (the server's figure)"
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return (
        f"not reported by the server; assume {tomorrow:%Y-%m-%d} 00:00 UTC or 24 hours after the "
        "first request of the day (unverified)"
    )


def stop_message(stop: Stop, provider: str = "Groq") -> str:
    why = {
        "budget_tokens": "the daily token budget is used up",
        "budget_requests": "the daily request budget is used up",
        "quota": f"{provider} reported that a daily quota is used up",
        "time_limit": "the overall time limit was reached",
    }[stop.reason]
    return (
        f"Stopped cleanly: {why}. This is not a failure and nothing was retried. "
        f"Remaining: {stop.remaining_units} unit(s), about {stop.remaining_requests} requests and "
        f"about {stop.remaining_tokens} tokens. The quota resets {stop.resets}. "
        "Run the same command again to resume; finished work is skipped."
    )


def execute(
    *,
    model: Any,
    stats: Any,
    checkpoint: Checkpoint,
    units: Sequence[Unit],
    cases: dict[str, Any],
    token_budget: int,
    request_budget: int,
    utc_now: Callable[[], datetime],
    progress: Callable[[str], None],
    after_routing: Callable[[], None] = lambda: None,
) -> Stop | None:
    """Work through the units not yet done. Returns why it stopped early, or None when whole.
    ``after_routing`` runs once the last routing unit of this run is saved, before any paired
    unit starts."""
    from .spike import SCENARIOS, run_paired, run_routing_eval

    date = f"{utc_now():%Y-%m-%d}"
    base = dict(checkpoint.day(date))
    todo = [u for u in units if not checkpoint.done(u)]

    def save() -> None:
        today = stats.as_dict() | {"tokens": stats.tokens}
        checkpoint.days[date] = {key: base.get(key, 0) + today[key] for key in COUNT_KEYS}
        checkpoint.save()

    def stop_for(reason: str, rest: Sequence[Unit], exc: Any = None) -> Stop:
        save()
        return Stop(
            reason,
            len(rest),
            sum(u.requests for u in rest),
            sum(u.tokens for u in rest),
            reset_text(getattr(exc, "reset_s", None), utc_now()),
        )

    for position, unit in enumerate(todo):
        rest = todo[position:]
        used_tokens = base.get("tokens", 0) + stats.tokens
        used_requests = base.get("requests", 0) + stats.requests
        if used_requests and used_requests + unit.requests > request_budget:
            return stop_for("budget_requests", rest)
        if used_tokens and used_tokens + unit.tokens > token_budget:
            return stop_for("budget_tokens", rest)
        if unit.kind == "routing":
            outcomes = run_routing_eval(model, [cases[unit.ident]], stats=stats)
            if not stats.limit_hit:
                checkpoint.routing[unit.ident] = outcomes[0].as_dict()
        else:
            scenario, repeat = (int(part) for part in unit.ident.split("-"))
            pairs, errors = run_paired(
                model, SCENARIOS, repeat + 1, stats=stats, only=[(scenario, repeat)]
            )
            if not stats.limit_hit:
                checkpoint.paired[unit.ident] = {
                    "pairs": [p.__dict__ for p in pairs],
                    "errors": errors,
                }
        if stats.limit_hit:  # the unit was cut short: it is not recorded and runs again later
            return stop_for(stats.stop_reason or "time_limit", rest, stats.stop_exc)
        save()
        progress(f"{unit.kind} {unit.ident} done ({len(todo) - position - 1} units left)")
        if unit.kind == "routing" and not any(u.kind == "routing" for u in todo[position + 1 :]):
            after_routing()  # the routing report is written before the first paired turn
    save()
    return None
