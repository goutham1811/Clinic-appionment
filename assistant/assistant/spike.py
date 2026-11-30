"""The Phase 3 spike: orchestrator plus Booking Agent against a stub backend (plan 8.8, 14).

It measures the three thresholds and applies the plan's rule for the fold decision:

- NFR-01  routing accuracy on the 100-message labelled set (orchestrator alone).
- NFR-02  latency added by the orchestrator hop: the end-to-end model time of a paired turn
          minus the single-agent baseline's. The orchestrator's own calls (routing call and
          final reply) are printed beside it as information only.
- NFR-03  tokens per turn against the single-agent baseline (all model calls in a turn).
- NFR-04  any miss means folding FAQ and Cancellation into the orchestrator.

Run it against the real model (spends money, needs ANTHROPIC_API_KEY, never runs in CI):

    python -m assistant.spike --out /tmp/spike-results

Or on a Google AI Studio free key (GEMINI_API_KEY), which labels the result PROVISIONAL:

    python -m assistant.spike --provider gemini --out /tmp/spike-results

It only ever sends the bundled synthetic cases; there is no option to feed in other text.
A turn that still fails after the adapter's retries counts as a failure, not as a missing row.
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

from . import gemini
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
PROVISIONAL_BASIS = "Gemini free tier, not the production model"
RERUN_COMMAND = (
    f"python -m assistant.spike --provider anthropic --model {DEFAULT_MODEL} "
    "--out /tmp/spike-results"
)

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
    backoff_s: float = 0.0  # waiting to retry, kept out of latency_s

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
            "backoff_s": round(self.backoff_s, 3),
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
            outcomes.append(
                RoutingOutcome(
                    case, None, error=type(exc).__name__, backoff_s=getattr(exc, "backoff_s", 0.0)
                )
            )
            continue
        outcomes.append(
            RoutingOutcome(
                case,
                decision.route,
                tokens=decision.tokens,
                latency_s=decision.latency_s,
                backoff_s=decision.backoff_s,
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
    backoff_s: float = 0.0  # waiting to retry across both designs; in no latency figure

    @property
    def end_to_end_delta_s(self) -> float:
        return self.multi_latency_s - self.single_latency_s


def run_paired(
    model: Model,
    scenarios: Sequence[Sequence[str]] = SCENARIOS,
    repeats: int = 3,
) -> tuple[list[PairedTurn], list[str]]:
    """Run each conversation through the orchestrator design and the single-agent baseline.

    A turn that fails, and each later turn of its conversation that therefore cannot run, adds
    one entry to ``errors``. Callers pass ``len(errors)`` on as the failed-turn count.
    """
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
                except Exception as exc:  # the type name only: no message text, no key
                    where = f"scenario {index} repeat {repeat}"
                    errors.append(f"{where} turn {turn}: {type(exc).__name__}")
                    errors.extend(
                        f"{where} turn {later}: not run after an earlier failure"
                        for later in range(turn + 1, len(scenario))
                    )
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
                        backoff_s=multi.backoff_s + single.backoff_s,
                    )
                )
    return pairs, errors


def end_to_end_latency(pairs: Sequence[PairedTurn], failed_turns: int = 0) -> tuple[float, float]:
    """p50 and p95 of the added latency per paired turn: orchestrator design minus baseline.

    A turn that failed counts as an infinite delay, so it can only push a percentile up and is
    never dropped. Routing treats a failed call the same way: as a miss.
    """
    delta = [p.end_to_end_delta_s for p in pairs] + [math.inf] * failed_turns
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
    if math.isinf(value):
        return "failed turns"
    return f"{value * 100:.1f}%" if unit == "%" else f"{value:.2f} {unit}"


def provisional_banner(basis: str, rerun: str) -> list[str]:
    return [
        f"**PROVISIONAL RESULT** ({basis}). Do not treat the fold decision below as final.",
        "Re-run on the production model, with ANTHROPIC_API_KEY set in your own terminal:",
        "",
        f"    {rerun}",
        "",
    ]


def render_report(
    report: SpikeReport,
    notes: Sequence[str] = (),
    provisional: str | None = None,
    rerun: str = RERUN_COMMAND,
) -> str:
    lines = [
        *(provisional_banner(provisional, rerun) if provisional else []),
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
    if provisional:
        decision += "PROVISIONAL "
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


def build_parser() -> argparse.ArgumentParser:
    """Every option the spike takes. None of them reads text from anywhere: the messages are
    the bundled synthetic cases and scenarios, always."""
    parser = argparse.ArgumentParser(prog="python -m assistant.spike", description=__doc__)
    parser.add_argument(
        "--provider",
        choices=["anthropic", "gemini"],
        default="anthropic",
        help="gemini runs on a Google AI Studio free key and labels the result PROVISIONAL",
    )
    parser.add_argument(
        "--model",
        default=None,
        help=f"default: ASSISTANT_MODEL, else {DEFAULT_MODEL} (anthropic) or "
        f"{gemini.DEFAULT_GEMINI_MODEL} (gemini)",
    )
    parser.add_argument(
        "--thinking",
        choices=["between_tools", "adaptive", "off"],
        default="between_tools",
        help="anthropic only. between_tools: no extended thinking (Sonnet 5.5). "
        "off: send no thinking field. Gemini runs with the model's own default.",
    )
    parser.add_argument("--repeats", type=int, default=3, help="paired runs per conversation")
    parser.add_argument("--routing-only", action="store_true", help="skip latency and tokens")
    parser.add_argument("--out", type=Path, help="write report.md and results.json here")
    return parser


def model_name(args: argparse.Namespace) -> str:
    if args.model:
        return args.model
    default = gemini.DEFAULT_GEMINI_MODEL if args.provider == "gemini" else DEFAULT_MODEL
    return os.environ.get("ASSISTANT_MODEL") or default


def build_model(args: argparse.Namespace, key: str | None) -> Model:
    """The real model for the chosen provider. Imports its SDK here, so tests never need one."""
    if args.provider == "gemini":
        if not key or not key.strip():  # the last guard: no live call can start without a key
            raise gemini.GeminiKeyMissing(
                f"No Gemini API key: set {gemini.GEMINI_KEY_ENV} or use {gemini.GEMINI_KEY_FILE}."
            )
        from google import genai
        from google.genai import types

        # One attempt in the SDK: the adapter does the retrying, so it can count and time it.
        client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)),
        )
        return gemini.GeminiModel(client, model_name(args), secrets=[key or ""])

    import anthropic

    from .model import AnthropicModel

    thinking = None if args.thinking == "off" else {"type": args.thinking}
    return AnthropicModel(anthropic.Anthropic(), model_name(args), thinking)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    key: str | None = None
    if args.provider == "gemini":
        try:
            key = gemini.load_gemini_key(os.environ, gemini.GEMINI_KEY_FILE)
        except gemini.GeminiKeyMissing as exc:  # includes an unusable key file
            print(exc, file=sys.stderr)
            return 2
    elif not os.environ.get("ANTHROPIC_API_KEY"):
        print("Set ANTHROPIC_API_KEY to run the spike against the real model.", file=sys.stderr)
        return 2
    try:
        model = build_model(args, key)
    except ImportError:
        print(
            "The Gemini provider needs the optional SDK: pip install -e '.[gemini]'",
            file=sys.stderr,
        )
        return 2

    provisional = PROVISIONAL_BASIS if args.provider == "gemini" else None
    name = model_name(args)
    thinking_label = args.thinking if args.provider == "anthropic" else "the model's default"
    run = RunSummary()
    print("Routing: 100 messages...", file=sys.stderr)
    run.outcomes = run_routing_eval(model, load_routing_set())
    routing_errors = sum(o.error is not None for o in run.outcomes)
    if not args.routing_only:
        print(f"Paired turns: {len(SCENARIOS)} conversations x {args.repeats}...", file=sys.stderr)
        run.pairs, run.errors = run_paired(model, repeats=args.repeats)

    measured_pairs = bool(run.pairs or run.errors)
    added_p50, added_p95 = (
        end_to_end_latency(run.pairs, len(run.errors)) if measured_pairs else (None, None)
    )
    report = evaluate(
        routing=routing_accuracy(run.outcomes),
        hop_p50=added_p50,
        hop_p95=added_p95,
        token_ratio=token_ratio(run.pairs) if run.pairs else None,
    )
    notes = [
        f"Provider `{args.provider}`, model `{name}`, thinking {thinking_label}, "
        f"{len(run.outcomes)} routing cases ({routing_errors} failed calls counted as misses), "
        f"{len(run.pairs)} paired turns completed, {len(run.errors)} failed turns. "
        "A failed turn counts against the latency thresholds as an unbounded delay. "
        f"p95 of {len(run.pairs) + len(run.errors)} samples is indicative only.",
    ]
    if run.pairs:
        hop = [p.hop_latency_s for p in run.pairs]
        notes.append(
            "Informational, orchestrator's own model calls per turn: "
            f"p50 {percentile(hop, 50):.2f} s, p95 {percentile(hop, 95):.2f} s."
        )
    backoff_s = sum(o.backoff_s for o in run.outcomes) + sum(p.backoff_s for p in run.pairs)
    if backoff_s:
        notes.append(
            f"Rate-limit handling: waiting to retry: {backoff_s:.1f} s in total, recorded "
            "separately and excluded from latency."
        )
    text = render_report(
        report,
        notes,
        provisional=provisional,
        rerun=RERUN_COMMAND,
    )
    print(text)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "report.md").write_text(text)
        (args.out / "results.json").write_text(
            json.dumps(
                {
                    "provider": args.provider,
                    "provisional": provisional is not None,
                    "model": name,
                    "thinking": args.thinking if args.provider == "anthropic" else None,
                    "backoff_s": round(backoff_s, 3),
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
