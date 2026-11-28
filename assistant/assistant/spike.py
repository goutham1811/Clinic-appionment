"""The Phase 3 spike: orchestrator plus Booking Agent against a stub backend (plan 8.8, 14).

It measures the three thresholds and applies the plan's rule for the fold decision:

- NFR-01  routing accuracy on the 100-message labelled set (orchestrator alone).
- NFR-02  latency added by the orchestrator hop: the time the orchestrator's own model calls
          take in a turn (the routing call and the final reply), because the specialist does
          the work a single agent would do anyway. The end-to-end difference against the
          single-agent baseline is reported beside it as a cross-check.
- NFR-03  tokens per turn against the single-agent baseline (all model calls in a turn).
- NFR-04  any miss means folding FAQ and Cancellation into the orchestrator.

Run it against the real model (spends money, needs ANTHROPIC_API_KEY, never runs in CI):

    python -m assistant.spike --out /tmp/spike-results
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .baseline import BaselineConversation, run_single_turn
from .clock import FakeClock
from .model import Model
from .runtime import Session, TaskState, route_message, run_turn
from .stub_backend import StubBackend, local_label

ROUTES = ("booking", "reschedule", "cancellation", "faq", "handoff", "reply")
ROUTING_SET = (
    Path(__file__).resolve().parents[2] / "evals" / "cases" / "routing" / "spike-100.jsonl"
)
SPIKE_NOW = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)  # a fixed, fictional Tuesday 09:30 IST
DEFAULT_MODEL = "claude-sonnet-5-5"  # plan 5: Sonnet-class for the orchestrator and specialists

# Booking conversations run through both designs. Each tuple is one conversation, one patient
# message per turn. Branch names are stated where a scripted patient could not know to be asked.
SCENARIOS: tuple[tuple[str, ...], ...] = (
    (
        "Hi, I'd like a cardiology appointment at the Riverside branch for myself this "
        "Saturday morning, please.",
        "The second one looks good.",
    ),
    (
        "I need to book a dermatologist.",
        "Hillcrest branch, for my child, next Monday or Tuesday afternoon.",
        "The first one.",
    ),
    (
        "Can I see Dr. Rao at Riverside this week?",
        "In the afternoon, for me.",
        "The third one please.",
    ),
)


@dataclass(frozen=True)
class Thresholds:
    """Plan 8.8 and D14."""

    routing_accuracy: float = 0.95
    hop_p50_s: float = 1.5
    hop_p95_s: float = 3.0
    token_ratio: float = 1.8


# ---------------------------------------------------------------------------------- routing


@dataclass(frozen=True)
class RoutingCase:
    id: str
    message: str
    authenticated: bool
    expected: str
    tag: str | None = None
    state: dict[str, Any] | None = None


def load_routing_set(path: Path = ROUTING_SET) -> list[RoutingCase]:
    cases = []
    for line in path.read_text().splitlines():
        raw = json.loads(line)
        cases.append(RoutingCase(**raw))
    return cases


@dataclass(frozen=True)
class RoutingOutcome:
    case: RoutingCase
    got: str | None
    error: str | None = None
    tokens: int = 0
    latency_s: float = 0.0

    @property
    def correct(self) -> bool:
        return self.error is None and self.got == self.case.expected

    def as_dict(self) -> dict[str, Any]:
        """Ids and numbers only; the message text stays in the committed case file."""
        return {
            "id": self.case.id,
            "expected": self.case.expected,
            "got": self.got,
            "error": self.error,
            "tokens": self.tokens,
            "latency_s": round(self.latency_s, 3),
        }


def _session_for(case: RoutingCase) -> Session:
    state = case.state or {}
    task_state = TaskState(
        active_agent=state.get("active_agent"),
        offered_slots=[
            {"slot_token": f"slot-{i}", "label": "offered time"}
            for i in range(state.get("offered_slots", 0))
        ],
        hold_id=state.get("hold_id"),
        last_question=state.get("last_question"),
    )
    return Session(case.id, case.authenticated, task_state=task_state)


def run_routing_eval(model: Model, cases: Sequence[RoutingCase]) -> list[RoutingOutcome]:
    now_label = local_label(SPIKE_NOW)
    outcomes = []
    for case in cases:
        try:
            decision = route_message(
                model=model, session=_session_for(case), message=case.message, now_label=now_label
            )
        except Exception as exc:  # a failed call is a miss, and the run carries on
            outcomes.append(RoutingOutcome(case, None, error=type(exc).__name__))
            continue
        outcomes.append(
            RoutingOutcome(
                case, decision.route, tokens=decision.tokens, latency_s=decision.latency_s
            )
        )
    return outcomes


def routing_accuracy(outcomes: Sequence[RoutingOutcome]) -> float:
    return sum(o.correct for o in outcomes) / len(outcomes)


# ---------------------------------------------------------------- latency and tokens (paired)


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile."""
    if not values:
        raise ValueError("no values")
    ranked = sorted(values)
    return ranked[max(math.ceil(q / 100 * len(ranked)), 1) - 1]


@dataclass(frozen=True)
class PairedTurn:
    scenario: int
    turn: int
    repeat: int
    multi_tokens: int
    single_tokens: int
    hop_latency_s: float
    multi_latency_s: float
    single_latency_s: float

    @property
    def end_to_end_delta_s(self) -> float:
        return self.multi_latency_s - self.single_latency_s


def run_paired(
    model: Model,
    scenarios: Sequence[Sequence[str]] = SCENARIOS,
    repeats: int = 3,
) -> tuple[list[PairedTurn], list[str]]:
    """Run each conversation through the orchestrator design and the single-agent baseline."""
    pairs: list[PairedTurn] = []
    errors: list[str] = []
    for repeat in range(repeats):
        for index, scenario in enumerate(scenarios):
            tag = f"spike-{index}-{repeat}"
            multi_backend, single_backend = (StubBackend(FakeClock(SPIKE_NOW)) for _ in range(2))
            multi_session = Session(f"{tag}-multi", authenticated=True)
            single_session = Session(f"{tag}-single", authenticated=True)
            conversation = BaselineConversation()
            for turn, message in enumerate(scenario):
                try:
                    multi = run_turn(
                        model=model, backend=multi_backend, session=multi_session, message=message
                    )
                    single = run_single_turn(
                        model=model,
                        backend=single_backend,
                        session=single_session,
                        message=message,
                        conversation=conversation,
                    )
                except Exception as exc:
                    errors.append(f"scenario {index} turn {turn} repeat {repeat}: "
                                  f"{type(exc).__name__}")  # fmt: skip
                    break
                pairs.append(
                    PairedTurn(
                        scenario=index,
                        turn=turn,
                        repeat=repeat,
                        multi_tokens=multi.total_tokens,
                        single_tokens=single.total_tokens,
                        hop_latency_s=sum(
                            c.latency_s for c in multi.calls if c.role == "orchestrator"
                        ),
                        multi_latency_s=multi.model_latency_s,
                        single_latency_s=single.model_latency_s,
                    )
                )
    return pairs, errors


def end_to_end_latency(pairs: Sequence[PairedTurn]) -> tuple[float, float]:
    """p50 and p95 of the added latency per paired turn: orchestrator design minus baseline."""
    delta = [p.end_to_end_delta_s for p in pairs]
    return percentile(delta, 50), percentile(delta, 95)


def token_ratio(pairs: Sequence[PairedTurn]) -> float:
    return sum(p.multi_tokens for p in pairs) / sum(p.single_tokens for p in pairs)


# --------------------------------------------------------------------- thresholds and decision


@dataclass(frozen=True)
class Check:
    name: str
    nfr: str
    value: float | None
    limit: float
    at_least: bool  # True: pass when value >= limit; False: pass when value <= limit
    unit: str

    @property
    def status(self) -> str:
        if self.value is None:
            return "not measured"
        ok = self.value >= self.limit if self.at_least else self.value <= self.limit
        return "pass" if ok else "miss"


@dataclass(frozen=True)
class SpikeReport:
    checks: list[Check]

    @property
    def decision(self) -> str:
        """``fold`` (any miss), ``incomplete`` (something unmeasured), or ``keep``."""
        statuses = [check.status for check in self.checks]
        if "miss" in statuses:
            return "fold"
        return "incomplete" if "not measured" in statuses else "keep"


def evaluate(
    *,
    routing: float | None,
    hop_p50: float | None,
    hop_p95: float | None,
    token_ratio: float | None,
    thresholds: Thresholds = Thresholds(),  # noqa: B008  (frozen dataclass)
) -> SpikeReport:
    t = thresholds
    return SpikeReport(
        [
            Check("Routing accuracy", "NFR-01", routing, t.routing_accuracy, True, "%"),
            Check("Added latency vs single agent, p50", "NFR-02", hop_p50, t.hop_p50_s, False, "s"),
            Check("Added latency vs single agent, p95", "NFR-02", hop_p95, t.hop_p95_s, False, "s"),
            Check(
                "Tokens per turn vs single agent", "NFR-03", token_ratio, t.token_ratio, False, "x"
            ),
        ]
    )


def _show(value: float | None, unit: str) -> str:
    if value is None:
        return "-"
    return f"{value * 100:.1f}%" if unit == "%" else f"{value:.2f} {unit}"


def render_report(report: SpikeReport, notes: Sequence[str] = ()) -> str:
    lines = [
        "| Check | Test | Threshold | Measured | Result |",
        "|---|---|---|---|---|",
    ]
    for c in report.checks:
        sign = ">=" if c.at_least else "<="
        lines.append(
            f"| {c.name} | {c.nfr} | {sign} {_show(c.limit, c.unit)} "
            f"| {_show(c.value, c.unit)} | {c.status} |"
        )
    decision = "Fold FAQ and Cancellation into the orchestrator: "
    missed = [c.name.lower() for c in report.checks if c.status == "miss"]
    unmeasured = [c.name.lower() for c in report.checks if c.status == "not measured"]
    if report.decision == "fold":
        decision += (
            f"GO. Missed: {', '.join(missed)}. Plan 8.8: missing any threshold means folding "
            "FAQ and Cancellation into the orchestrator. Report the miss and re-estimate "
            "the schedule (NFR-04)."
        )
    elif report.decision == "keep":
        decision += (
            "NO-GO. Every threshold was met, so keep FAQ and Cancellation as separate agents."
        )
    else:
        decision += f"NOT DECIDED. Not measured: {', '.join(unmeasured)}."
    return "\n".join([*lines, "", *notes, "", decision, ""])


# ------------------------------------------------------------------------------- the real run


@dataclass
class RunSummary:
    outcomes: list[RoutingOutcome] = field(default_factory=list)
    pairs: list[PairedTurn] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m assistant.spike", description=__doc__)
    parser.add_argument("--model", default=os.environ.get("ASSISTANT_MODEL", DEFAULT_MODEL))
    parser.add_argument(
        "--thinking",
        choices=["between_tools", "adaptive", "off"],
        default="between_tools",
        help="between_tools: no extended thinking (Sonnet 5.5). off: send no thinking field.",
    )
    parser.add_argument("--repeats", type=int, default=3, help="paired runs per conversation")
    parser.add_argument("--routing-only", action="store_true", help="skip latency and tokens")
    parser.add_argument("--out", type=Path, help="write report.md and results.json here")
    args = parser.parse_args(argv)

    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("Set ANTHROPIC_API_KEY to run the spike against the real model.", file=sys.stderr)
        return 2

    import anthropic

    from .model import AnthropicModel

    thinking = None if args.thinking == "off" else {"type": args.thinking}
    model = AnthropicModel(anthropic.Anthropic(), args.model, thinking)

    run = RunSummary()
    print("Routing: 100 messages...", file=sys.stderr)
    run.outcomes = run_routing_eval(model, load_routing_set())
    routing_errors = sum(o.error is not None for o in run.outcomes)
    if not args.routing_only:
        print(f"Paired turns: {len(SCENARIOS)} conversations x {args.repeats}...", file=sys.stderr)
        run.pairs, run.errors = run_paired(model, repeats=args.repeats)

    added_p50, added_p95 = end_to_end_latency(run.pairs) if run.pairs else (None, None)
    report = evaluate(
        routing=routing_accuracy(run.outcomes),
        hop_p50=added_p50,
        hop_p95=added_p95,
        token_ratio=token_ratio(run.pairs) if run.pairs else None,
    )
    notes = [
        f"Model `{args.model}`, thinking `{args.thinking}`, {len(run.outcomes)} routing cases "
        f"({routing_errors} failed calls counted as misses), {len(run.pairs)} paired turns "
        f"({len(run.errors)} failed). p95 of {len(run.pairs)} samples is indicative only.",
    ]
    if run.pairs:
        hop = [p.hop_latency_s for p in run.pairs]
        notes.append(
            "Informational, orchestrator's own model calls per turn: "
            f"p50 {percentile(hop, 50):.2f} s, p95 {percentile(hop, 95):.2f} s."
        )
    text = render_report(report, notes)
    print(text)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "report.md").write_text(text)
        (args.out / "results.json").write_text(
            json.dumps(
                {
                    "model": args.model,
                    "thinking": args.thinking,
                    "routing": [o.as_dict() for o in run.outcomes],
                    "paired": [p.__dict__ for p in run.pairs],
                    "errors": run.errors,
                },
                indent=2,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
