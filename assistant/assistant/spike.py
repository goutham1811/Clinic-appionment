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
Each request has a timeout (``--request-timeout-s``, 60 s) and the whole run a wall-clock limit
(``--max-minutes``, 45); progress goes to stderr, so a stalled run is never silent.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import gemini, groq, groq_run, nvidia
from .baseline import BaselineConversation, run_single_turn
from .clock import FakeClock
from .model import Model, ModelCallFailed, ModelReply, ModelRequest, RunLimitReached
from .runtime import Session, TaskState, route_message, run_turn
from .stub_backend import StubBackend, local_label

ROUTES = ("booking", "reschedule", "cancellation", "faq", "handoff", "reply")
ROUTING_SET = (
    Path(__file__).resolve().parents[2] / "evals" / "cases" / "routing" / "spike-100.jsonl"
)
SPIKE_NOW = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)  # a fixed, fictional Tuesday 09:30 IST
DEFAULT_MODEL = "claude-sonnet-5-5"  # plan 5: Sonnet-class for the orchestrator and specialists
PROVISIONAL_BASIS = "Gemini free tier, not the production model"
GROQ_PROVISIONAL_BASIS = "Groq free tier (gpt-oss), not the production model"
NVIDIA_PROVISIONAL_BASIS = "NVIDIA-hosted MiniMax (free stand-in), not the production model"
RESUMABLE = ("groq", "nvidia")  # providers run as resumable checkpointed units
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


# ------------------------------------------------------------- run counts and the time limit

BATCH = 10  # routing cases per progress line
MULTI_CALLS_PER_TURN = 3  # orchestrator routes, Booking Agent works, orchestrator replies
SINGLE_CALLS_PER_TURN = 1  # the single-agent baseline
EXIT_TIME_LIMIT = 3


@dataclass
class RunStats:
    """Exact counts for the whole run, kept by ``MeteredModel`` and the two loops."""

    clock: Callable[[], float] = time.monotonic
    limit_s: float | None = None
    requests: int = 0  # every attempt sent, retries included
    retries: int = 0
    timeouts: int = 0  # attempts that timed out
    timed_out_turns: int = 0  # turns that failed because their last attempt timed out
    failed: int = 0  # turns that failed (routing cases, and paired turns that could not run)
    timeout_wait_s: float = 0.0  # time spent in timed-out attempts: in no latency figure
    backoff_s: float = 0.0  # time spent waiting to retry: in no latency figure
    limit_hit: bool = False
    tokens: int = 0  # tokens of every reply received (prompt plus output); not in as_dict
    stop_exc: RunLimitReached | None = None  # what ended the run early: time limit or a quota
    started: float = field(init=False)

    def __post_init__(self) -> None:
        self.started = self.clock()

    def elapsed_s(self) -> float:
        return self.clock() - self.started

    def remaining_s(self) -> float | None:
        return None if self.limit_s is None else self.limit_s - self.elapsed_s()

    def add_call(self, source: Any) -> None:
        """Add a reply, or the failure that ended a call: both carry the same four numbers."""
        attempts = getattr(source, "attempts", 1)
        self.requests += attempts
        self.retries += max(attempts - 1, 0)
        self.timeouts += source.timeouts
        self.timeout_wait_s += source.timeout_wait_s
        self.backoff_s += source.backoff_s

    def as_dict(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "retries": self.retries,
            "failed": self.failed,
            "timeouts": self.timeouts,
            "timed_out_turns": self.timed_out_turns,
            "timeout_wait_s": round(self.timeout_wait_s, 3),
            "backoff_s": round(self.backoff_s, 3),
        }

    def stop(self, exc: RunLimitReached) -> None:
        self.limit_hit = True
        self.stop_exc = exc

    @property
    def stop_reason(self) -> str | None:
        """ "time_limit", "quota" (a per-day limit) or None while the run is whole."""
        if not self.limit_hit:
            return None
        return getattr(self.stop_exc, "stop_reason", "time_limit")

    def note_failure(self, exc: Exception, turns: int = 1) -> None:
        self.failed += turns
        self.timed_out_turns += bool(getattr(exc, "timed_out", False))


class MeteredModel:
    """Counts every request and refuses to start one after the overall time limit.

    It also hands the adapter the time left, so that no single request or wait can outlast it.
    """

    def __init__(self, inner: Model, stats: RunStats):
        self._inner = inner
        self._stats = stats
        bind = getattr(inner, "bind_budget", None)
        if bind is not None:
            bind(stats.remaining_s)

    def create(self, request: ModelRequest) -> ModelReply:
        left = self._stats.remaining_s()
        if left is not None and left <= 0:
            raise RunLimitReached("the overall run time limit was reached", attempts=0)
        try:
            reply = self._inner.create(request)
        except Exception as exc:
            if hasattr(exc, "timeouts"):
                self._stats.add_call(exc)
            else:
                self._stats.requests += 1
            raise
        self._stats.add_call(reply)
        self._stats.tokens += reply.usage.total
        return reply


def expected_requests(*, repeats: int, routing_only: bool, max_attempts: int) -> tuple[int, int]:
    """An estimate of the requests in a run, and the most it could take if every one retried.

    One request per routing case, plus for each paired turn the calls both designs make when the
    Booking Agent answers in one round. A turn that needs more rounds sends more.
    """
    turns = sum(len(scenario) for scenario in SCENARIOS) * repeats
    paired = 0 if routing_only else turns * (MULTI_CALLS_PER_TURN + SINGLE_CALLS_PER_TURN)
    estimate = len(load_routing_set()) + paired
    return estimate, estimate * max_attempts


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
    """Read a routing set. An optional first-line ``{"meta": {...}}`` (see ``held-out.jsonl``) is
    skipped, so every routing file keeps one case format."""
    cases = []
    for line in path.read_text().splitlines():
        raw = json.loads(line)
        if "meta" in raw:
            continue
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
    timeouts: int = 0  # timed-out attempts, also kept out of latency_s
    timeout_wait_s: float = 0.0
    timed_out: bool = False  # the call failed because its last attempt timed out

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
            "timeouts": self.timeouts,
            "timeout_wait_s": round(self.timeout_wait_s, 3),
            "timed_out": self.timed_out,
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


def run_routing_eval(
    model: Model,
    cases: Sequence[RoutingCase],
    *,
    stats: RunStats | None = None,
    progress: Callable[[str, int, int], None] | None = None,
) -> list[RoutingOutcome]:
    """Route every case. A failed call is a miss and the run carries on; the overall time limit
    ends the loop early, with ``stats.limit_hit`` set, and the outcomes so far are returned."""
    stats = stats or RunStats()
    now_label = local_label(SPIKE_NOW)
    outcomes = []
    for position, case in enumerate(cases, 1):
        try:
            decision = route_message(
                model=model, session=_session_for(case), message=case.message, now_label=now_label
            )
        except RunLimitReached as exc:
            stats.stop(exc)
            break
        except Exception as exc:
            stats.note_failure(exc)
            outcomes.append(
                RoutingOutcome(
                    case,
                    None,
                    error=type(exc).__name__,
                    backoff_s=getattr(exc, "backoff_s", 0.0),
                    timeouts=getattr(exc, "timeouts", 0),
                    timeout_wait_s=getattr(exc, "timeout_wait_s", 0.0),
                    timed_out=bool(getattr(exc, "timed_out", False)),
                )
            )
        else:
            outcomes.append(
                RoutingOutcome(
                    case,
                    decision.route,
                    tokens=decision.tokens,
                    latency_s=decision.latency_s,
                    backoff_s=decision.backoff_s,
                    timeouts=decision.timeouts,
                    timeout_wait_s=decision.timeout_wait_s,
                )
            )
        if progress and (position % BATCH == 0 or position == len(cases)):
            progress("routing", position, len(cases))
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
    timeouts: int = 0  # timed-out attempts across both designs
    timeout_wait_s: float = 0.0  # their time, in no latency figure either

    @property
    def end_to_end_delta_s(self) -> float:
        return self.multi_latency_s - self.single_latency_s


def run_paired(
    model: Model,
    scenarios: Sequence[Sequence[str]] = SCENARIOS,
    repeats: int = 3,
    *,
    stats: RunStats | None = None,
    progress: Callable[[str, int, int], None] | None = None,
    only: Sequence[tuple[int, int]] | None = None,
) -> tuple[list[PairedTurn], list[str]]:
    """Run each conversation through the orchestrator design and the single-agent baseline.

    A turn that fails, and each later turn of its conversation that therefore cannot run, adds
    one entry to ``errors``. Callers pass ``len(errors)`` on as the failed-turn count. The overall
    time limit ends the run early, with ``stats.limit_hit`` set. ``only`` limits the run to those
    (scenario index, repeat) pairs, for a run that resumes from a checkpoint.
    """
    stats = stats or RunStats()
    total = sum(len(scenario) for scenario in scenarios) * repeats
    if only is not None:
        total = sum(len(scenarios[index]) for index, _ in only)
    done = 0
    pairs: list[PairedTurn] = []
    errors: list[str] = []
    for repeat in range(repeats):
        for index, scenario in enumerate(scenarios):
            if only is not None and (index, repeat) not in only:
                continue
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
                except RunLimitReached as exc:
                    stats.stop(exc)
                    return pairs, errors
                except Exception as exc:  # the type name only: no message text, no key
                    where = f"scenario {index} repeat {repeat}"
                    errors.append(f"{where} turn {turn}: {type(exc).__name__}")
                    errors.extend(
                        f"{where} turn {later}: not run after an earlier failure"
                        for later in range(turn + 1, len(scenario))
                    )
                    skipped = len(scenario) - turn - 1
                    stats.note_failure(exc, 1 + skipped)
                    done += 1 + skipped
                    if progress:
                        progress("paired", done, total)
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
                        timeouts=multi.timeouts + single.timeouts,
                        timeout_wait_s=multi.timeout_wait_s + single.timeout_wait_s,
                    )
                )
                done += 1
                if progress:
                    progress("paired", done, total)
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


def _positive(text: str) -> float:
    value = float(text)
    if value <= 0:
        raise argparse.ArgumentTypeError("must be more than 0")
    return value


def build_parser() -> argparse.ArgumentParser:
    """Every option the spike takes. None of them reads text from anywhere: the messages are
    the bundled synthetic cases and scenarios, always."""
    parser = argparse.ArgumentParser(prog="python -m assistant.spike", description=__doc__)
    parser.add_argument(
        "--provider",
        choices=["anthropic", "gemini", "groq", "nvidia"],
        default="anthropic",
        help="gemini (Google AI Studio free key) and groq (free key, daily token batches with "
        "resume) and nvidia (free key, hosted MiniMax, same resume) label the result PROVISIONAL",
    )
    parser.add_argument(
        "--model",
        default=None,
        help=f"default: ASSISTANT_MODEL, else {DEFAULT_MODEL} (anthropic) or "
        f"{gemini.DEFAULT_GEMINI_MODEL} (gemini), {groq.DEFAULT_GROQ_MODEL} (groq) or "
        f"{nvidia.DEFAULT_NVIDIA_MODEL} (nvidia)",
    )
    parser.add_argument(
        "--thinking",
        choices=["between_tools", "adaptive", "off"],
        default="between_tools",
        help="anthropic only. between_tools: no extended thinking (Sonnet 5.5). "
        "off: send no thinking field. Gemini runs with the model's own default.",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=None,
        help="paired runs per conversation (default 3; 1 for the provisional groq run)",
    )
    parser.add_argument("--routing-only", action="store_true", help="skip latency and tokens")
    parser.add_argument(
        "--phase",
        choices=groq_run.PHASES,
        default=None,
        help="groq only: routing (the 100 routing messages, orchestrator prompts only, then its "
        "accuracy report), paired (the paired turns) or all (routing first, then paired; "
        "default). Each phase is checkpointed and resumable. --routing-only is --phase routing",
    )
    parser.add_argument(
        "--measure",
        action="store_true",
        help="groq only, live: send the same small request twice, report prompt tokens and the "
        "rate-limit headers around each call, measure the real tokens per call of one routing "
        "message and one paired turn, save them to the measure file, then stop",
    )
    parser.add_argument(
        "--measure-file",
        type=Path,
        default=None,
        help="groq only: the saved --measure numbers the plan print uses. Default: measure.json "
        "in --state-dir",
    )
    parser.add_argument(
        "--request-timeout-s",
        type=_positive,
        default=gemini.DEFAULT_TIMEOUT_S,
        help="gemini and groq: seconds one request may take before it counts as a timed-out "
        "attempt and is retried (default 60)",
    )
    parser.add_argument(
        "--max-minutes",
        type=_positive,
        default=45,
        help="wall-clock limit for the whole run; when it is reached the run stops, writes a "
        "partial record and exits with status 3 (default 45)",
    )
    parser.add_argument("--out", type=Path, help="write report.md and results.json here")
    parser.add_argument(
        "--check",
        action="store_true",
        help="groq only: send one tiny prompt with one trivial tool, print yes/no and rate-limit "
        "numbers, then stop",
    )
    parser.add_argument(
        "--daily-token-budget",
        type=int,
        default=None,
        help="groq and nvidia (nvidia: no limit unless given): tokens to spend in one UTC "
        "day before stopping cleanly (groq default 160000, "
        "under the account's 200000)",
    )
    parser.add_argument(
        "--daily-request-budget",
        type=int,
        default=None,
        help="groq and nvidia (nvidia: no limit unless given): requests to send in one UTC "
        "day before stopping cleanly (groq default 800, "
        "under the account's 1000)",
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=None,
        help="groq only: where the resumable checkpoint (ids and numbers) lives, outside the "
        "repository. Default: --out if given, else ~/.local/state/clinic-spike/groq",
    )
    return parser


def model_name(args: argparse.Namespace) -> str:
    if args.model:
        return args.model
    default = {
        "gemini": gemini.DEFAULT_GEMINI_MODEL,
        "groq": groq.DEFAULT_GROQ_MODEL,
        "nvidia": nvidia.DEFAULT_NVIDIA_MODEL,
    }.get(args.provider, DEFAULT_MODEL)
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
        # HttpOptions.timeout is in milliseconds; the adapter sends the same value on each
        # request (cut to the time left in the run).
        client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(
                timeout=int(args.request_timeout_s * 1000),
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        return gemini.GeminiModel(
            client, model_name(args), timeout_s=args.request_timeout_s, secrets=[key or ""]
        )

    if args.provider == "groq":
        if not key or not key.strip():
            raise groq.GroqKeyMissing(
                f"No Groq API key: set {groq.GROQ_KEY_ENV} or use {groq.GROQ_KEY_FILE}."
            )
        import openai

        # One attempt in the SDK: the adapter retries, paces and counts. A short connect time
        # keeps a dead network from hiding behind the per-request timeout.
        client = openai.OpenAI(
            api_key=key,
            base_url=groq.GROQ_BASE_URL,
            max_retries=0,
            timeout=args.request_timeout_s,
        )
        return groq.GroqModel(
            client, model_name(args), timeout_s=args.request_timeout_s, secrets=[key]
        )

    if args.provider == "nvidia":
        if not key or not key.strip():
            raise groq.GroqKeyMissing(
                f"No NVIDIA API key: set {nvidia.NVIDIA_KEY_ENV} or use {nvidia.NVIDIA_KEY_FILE}."
            )
        import openai

        client = openai.OpenAI(
            api_key=key,
            base_url=nvidia.NVIDIA_BASE_URL,
            max_retries=0,
            timeout=args.request_timeout_s,
        )
        return groq.GroqModel(
            client,
            model_name(args),
            reasoning_effort=None,
            hide_reasoning=False,
            rpm_safe=nvidia.RPM_SAFE,
            max_request_tokens=nvidia.MAX_REQUEST_TOKENS,
            max_output_tokens=2048,  # the model reasons before it answers; reasoning counts
            timeout_s=args.request_timeout_s,
            secrets=[key],
        )

    import anthropic

    from .model import AnthropicModel

    thinking = None if args.thinking == "off" else {"type": args.thinking}
    return AnthropicModel(anthropic.Anthropic(), model_name(args), thinking)


def _state_dir(args: argparse.Namespace) -> Path:
    default = groq_run.DEFAULT_STATE_DIR
    if args.provider == "nvidia":
        default = default.with_name("nvidia")
    return args.state_dir or args.out or default


def _minutes(value: float) -> str:
    return f"{value:g} minute" + ("" if value == 1 else "s")


def _say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def main(
    argv: Sequence[str] | None = None,
    *,
    clock: Callable[[], float] = time.monotonic,
    utc_now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    args = build_parser().parse_args(argv)
    if (args.check or args.measure) and args.provider not in RESUMABLE:
        print("--check and --measure are only for --provider groq or nvidia.", file=sys.stderr)
        return 2
    if args.provider not in RESUMABLE and (args.phase or args.measure_file):
        print("--phase and --measure-file are only for --provider groq or nvidia.", file=sys.stderr)
        return 2
    if args.daily_token_budget is None:
        args.daily_token_budget = (
            nvidia.NO_DAILY_LIMIT
            if args.provider == "nvidia"
            else groq_run.DEFAULT_DAILY_TOKEN_BUDGET
        )
    if args.daily_request_budget is None:
        args.daily_request_budget = (
            nvidia.NO_DAILY_LIMIT
            if args.provider == "nvidia"
            else groq_run.DEFAULT_DAILY_REQUEST_BUDGET
        )
    if args.routing_only and args.phase in ("paired", "all"):
        print("--routing-only means --phase routing; use one of them.", file=sys.stderr)
        return 2
    if args.phase is None:
        args.phase = "routing" if args.routing_only else "all"
    args.routing_only = args.phase == "routing"
    if args.repeats is None:
        args.repeats = 1 if args.provider in RESUMABLE else 3
    key: str | None = None
    if args.provider in ("gemini", "groq", "nvidia"):
        loader, key_file, missing = {
            "gemini": (gemini.load_gemini_key, gemini.GEMINI_KEY_FILE, gemini.GeminiKeyMissing),
            "groq": (groq.load_groq_key, groq.GROQ_KEY_FILE, groq.GroqKeyMissing),
            "nvidia": (nvidia.load_nvidia_key, nvidia.NVIDIA_KEY_FILE, groq.GroqKeyMissing),
        }[args.provider]
        try:
            key = loader(os.environ, key_file)
        except missing as exc:  # includes an unusable key file
            print(exc, file=sys.stderr)
            return 2
    elif not os.environ.get("ANTHROPIC_API_KEY"):
        print("Set ANTHROPIC_API_KEY to run the spike against the real model.", file=sys.stderr)
        return 2
    if args.provider in RESUMABLE and not args.check:
        try:
            groq_run.check_state_dir(_state_dir(args))
        except groq_run.StateDirInRepo as exc:
            print(exc, file=sys.stderr)
            return 2
    try:
        built = build_model(args, key)
    except ImportError:
        extra = "gemini" if args.provider == "gemini" else "groq"  # one OpenAI-style extra
        print(
            f"The {extra.capitalize()} provider needs the optional SDK: "
            f"pip install -e '.[{extra}]'",
            file=sys.stderr,
        )
        return 2

    if args.check:
        return _run_check(built, args)
    if args.measure:
        return _run_measure(built, args, clock)

    provisional = {
        "gemini": PROVISIONAL_BASIS,
        "groq": GROQ_PROVISIONAL_BASIS,
        "nvidia": NVIDIA_PROVISIONAL_BASIS,
    }.get(args.provider)
    rerun = RERUN_COMMAND
    name = model_name(args)
    thinking_label = args.thinking if args.provider == "anthropic" else "the model's default"
    if args.provider in RESUMABLE:
        thinking_label = (
            "low reasoning effort" if args.provider == "groq" else "the model's default effort"
        )
    limit_s = args.max_minutes * 60
    stats = RunStats(clock=clock, limit_s=limit_s)
    model = MeteredModel(built, stats)

    def progress(kind: str, position: int, total: int) -> None:
        unit = "cases" if kind == "routing" else "turns"
        _say(
            f"[progress] {kind} {position} of {total} {unit} | failed {stats.failed} | "
            f"timeouts {stats.timeouts} | elapsed {stats.elapsed_s():.0f} s"
        )

    run = RunSummary()
    quota_stop: groq_run.Stop | None = None
    days: dict[str, Any] = {}
    counts: dict[str, Any]
    if args.provider in RESUMABLE:
        outcome = _run_groq(args, model, stats, name, utc_now)
        if isinstance(outcome, int):
            return outcome
        run, quota_stop, counts, days = outcome
    else:
        attempts = 5 if args.provider == "gemini" else 1  # the adapter's bound; SDK retries
        estimate, upper = expected_requests(
            repeats=args.repeats, routing_only=args.routing_only, max_attempts=attempts
        )
        bound = (
            f", at most {upper} if every request used all {attempts} attempts"
            if attempts > 1
            else ""
        )
        timeout_label = (
            f" Each request times out after {args.request_timeout_s:g} s and is retried."
            if args.provider == "gemini"
            else ""
        )
        _say(
            f"Model: {name}. Expected: about {estimate} requests (an estimate{bound})."
            f"{timeout_label} The run stops after {_minutes(args.max_minutes)}."
        )
        _say(f"Routing: {len(load_routing_set())} messages...")
        run.outcomes = run_routing_eval(model, load_routing_set(), stats=stats, progress=progress)
        if not args.routing_only and not stats.limit_hit:
            _say(f"Paired turns: {len(SCENARIOS)} conversations x {args.repeats}...")
            run.pairs, run.errors = run_paired(
                model, repeats=args.repeats, stats=stats, progress=progress
            )
        counts = stats.as_dict()

    routing_errors = sum(o.error is not None for o in run.outcomes)
    counts_note = (
        f"{counts['requests']} requests ({counts['retries']} retries), {counts['timeouts']} "
        f"timed-out attempts, {counts['timed_out_turns']} turns timed out "
        f"({counts['timeout_wait_s']:.1f} s in timed-out attempts, recorded separately and "
        "excluded from latency)."
    )
    if args.provider in RESUMABLE:
        counts_note += (
            f" {counts['tokens']} tokens over {len(days)} day(s) "
            f"({', '.join(sorted(days))}); every day is merged here."
        )
    stopped = stats.limit_hit or quota_stop is not None
    if stopped:
        if quota_stop is not None:
            stop = groq_run.stop_message(
                quota_stop, "NVIDIA" if args.provider == "nvidia" else "Groq"
            )
            partial_banner = (
                "**PARTIAL RUN**: stopped on a daily budget or quota. No decision is drawn."
            )
            code = (
                EXIT_TIME_LIMIT if quota_stop.reason == "time_limit" else groq_run.EXIT_QUOTA_STOP
            )
        else:
            stop = (
                f"the overall time limit of {_minutes(args.max_minutes)} was reached after "
                f"{stats.elapsed_s():.0f} s"
            )
            partial_banner = (
                "**PARTIAL RUN**: stopped at the overall time limit. No decision is drawn."
            )
            code = EXIT_TIME_LIMIT
        notes = [
            f"Provider `{args.provider}`, model `{name}`. The run stopped because {stop}: "
            f"{len(run.outcomes)} routing cases, {len(run.pairs)} paired turns completed, "
            f"{counts['failed']} failed turns. {counts_note}"
        ]
        lines = [
            *(provisional_banner(provisional, rerun) if provisional else []),
            partial_banner,
            "",
            *notes,
            "",
        ]
        text = "\n".join(lines)
        _say(f"{stop if quota_stop is not None else f'Stopped: {stop}.'}")
        _say("A partial record was written; this run decides nothing.")
    else:
        measured_pairs = bool(run.pairs or run.errors)
        added_p50, added_p95 = (
            end_to_end_latency(run.pairs, len(run.errors)) if measured_pairs else (None, None)
        )
        report = evaluate(
            routing=routing_accuracy(run.outcomes) if run.outcomes else None,
            hop_p50=added_p50,
            hop_p95=added_p95,
            token_ratio=token_ratio(run.pairs) if run.pairs else None,
        )
        notes = [
            f"Provider `{args.provider}`, model `{name}`, thinking {thinking_label}, "
            f"{len(run.outcomes)} routing cases ({routing_errors} failed calls counted as "
            f"misses), {len(run.pairs)} paired turns completed, {len(run.errors)} failed turns. "
            "A failed turn counts against the latency thresholds as an unbounded delay. "
            f"p95 of {len(run.pairs) + len(run.errors)} samples is indicative only.",
            counts_note,
        ]
        if run.pairs:
            hop = [p.hop_latency_s for p in run.pairs]
            notes.append(
                "Informational, orchestrator's own model calls per turn: "
                f"p50 {percentile(hop, 50):.2f} s, p95 {percentile(hop, 95):.2f} s."
            )
        if counts["backoff_s"]:
            notes.append(
                f"Rate-limit handling: waiting to retry: {counts['backoff_s']:.1f} s in total, "
                "recorded separately and excluded from latency."
            )
        text = render_report(report, notes, provisional=provisional, rerun=rerun)
        code = 0
    print(text)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "report.md").write_text(text)
        stopped_by = (
            quota_stop.reason if quota_stop else ("time_limit" if stats.limit_hit else None)
        )
        (args.out / "results.json").write_text(
            json.dumps(
                {
                    "provider": args.provider,
                    "provisional": provisional is not None,
                    "model": name,
                    "thinking": args.thinking if args.provider == "anthropic" else None,
                    "partial": stopped,
                    "stopped_by": stopped_by,
                    "request_timeout_s": args.request_timeout_s,
                    "max_minutes": args.max_minutes,
                    "elapsed_s": round(stats.elapsed_s(), 3),
                    "counts": counts,
                    **({"days": days} if args.provider in RESUMABLE else {}),
                    "backoff_s": round(counts["backoff_s"], 3),
                    "routing": [o.as_dict() for o in run.outcomes],
                    "paired": [p.__dict__ for p in run.pairs],
                    "errors": run.errors,
                },
                indent=2,
            )
        )
    return code


def _run_check(built: Model, args: argparse.Namespace) -> int:
    """The first live call: one tiny prompt, one trivial tool. Numbers and yes/no only."""
    assert isinstance(built, groq.GroqModel)
    result = groq.run_check(built)
    yes = {True: "yes", False: "no"}
    _say(f"Check on {model_name(args)}:")
    _say(f"  key accepted: {yes[result.key_works]}")
    _say(f"  tool call came back: {yes[result.tool_call_returned]}")
    _say(f"  tool result round-trip: {yes[result.round_trip_ok]}")
    _say(f"  tokens used: {result.tokens}")
    for header, value in sorted(result.rate_limits.items()):
        _say(f"  {header}: {value}")
    if result.problem:
        _say(f"  problem: {result.problem}")
    return 0 if result.ok else 1


def _run_measure(built: Model, args: argparse.Namespace, clock: Callable[[], float]) -> int:
    """Live, run later by another worker. Numbers only; nothing sensitive is printed or saved.

    1. The same small request twice in a row, with prompt tokens (and any cached count) from
       usage and the x-ratelimit-remaining-tokens and -requests values before and after each
       call: is a repeated prefix counted less?
    2. The real tokens per call of one routing message and of one paired turn.
    The two per-call numbers are saved to the measure file the plan print reads.
    """
    name = model_name(args)
    state_dir = groq_run.check_state_dir(_state_dir(args))
    target = args.measure_file or state_dir / groq_run.MEASURE_NAME
    _say(f"Measuring on {name}: about 2 small requests, 1 routing call and 1 paired turn.")
    stats = RunStats(clock=clock, limit_s=args.max_minutes * 60)
    model = MeteredModel(built, stats)
    try:
        calls = groq.measure_repeated_request(built)  # type: ignore[arg-type]
        for number, call in enumerate(calls, 1):
            _say(
                f"  small request {number}: prompt tokens {call.prompt_tokens} "
                f"(cached {call.cached_tokens}), output tokens {call.output_tokens}"
            )
            for label, seen in (("before", call.before), ("after", call.after)):
                shown = ", ".join(f"{k}={v}" for k, v in sorted(seen.items())) or "not reported"
                _say(f"    {label}: {shown}")
        if len(calls) == 2:
            _say(
                f"  second call's prompt tokens minus the first's: "
                f"{calls[1].prompt_tokens - calls[0].prompt_tokens}"
            )
        routing = run_routing_eval(model, load_routing_set()[:1], stats=stats)
        if stats.failed or not routing or routing[0].error:
            raise RuntimeError("the routing call failed")
        routing_tokens = stats.tokens
        routing_calls = stats.requests
        before_tokens, before_requests = stats.tokens, stats.requests
        pairs, errors = run_paired(model, [SCENARIOS[0][:1]], 1, stats=stats)
        if errors or not pairs:
            raise RuntimeError("the paired turn failed")
    except (ModelCallFailed, RuntimeError) as exc:
        _say(f"Measure failed: {str(exc)[:200]}. Nothing was saved.")
        return 1
    paired_calls = stats.requests - before_requests
    routing_per_call = round(routing_tokens / max(routing_calls, 1))
    paired_per_call = round((stats.tokens - before_tokens) / max(paired_calls, 1))
    _say(
        f"Measured tokens per call: {routing_per_call} for a routing call "
        f"({routing_calls} call), {paired_per_call} for a paired-turn call "
        f"({paired_calls} calls across both designs)."
    )
    groq_run.save_measure(
        target,
        {
            "model": name,
            "routing_tokens_per_call": routing_per_call,
            "paired_tokens_per_call": paired_per_call,
            "small_request_prompt_tokens": [c.prompt_tokens for c in calls],
            "small_request_cached_tokens": [c.cached_tokens for c in calls],
        },
    )
    _say(f"Saved to {target}. The next plan print will use these numbers.")
    return 0


def _run_groq(
    args: argparse.Namespace,
    model: Model,
    stats: RunStats,
    name: str,
    utc_now: Callable[[], datetime],
) -> tuple[RunSummary, groq_run.Stop | None, dict[str, Any], dict[str, Any]] | int:
    """Plan, print the plan, resume from the checkpoint and run the units not yet done."""
    cases = load_routing_set()
    by_id = {case.id: case for case in cases}
    sizes = groq_run.measure_sizes(_session_for, cases[0], local_label(SPIKE_NOW))
    max_request = groq.MAX_REQUEST_TOKENS
    if args.provider == "nvidia":
        max_request = nvidia.MAX_REQUEST_TOKENS
    too_big = sizes.over(max_request - 1024)
    if too_big:
        _say(
            f"Refused before sending anything: {'; '.join(too_big)}, over the "
            f"{max_request} tokens one request may use."
        )
        return 2
    state_dir = groq_run.check_state_dir(_state_dir(args))
    try:
        measured = groq_run.load_measure(
            args.measure_file or state_dir / groq_run.MEASURE_NAME, name
        )
    except groq_run.MeasureUnusable as exc:
        print(exc, file=sys.stderr)
        return 2
    per_call = measured or groq_run.estimated_per_call(sizes)
    units = groq_run.plan_units(
        cases, SCENARIOS, args.repeats, args.phase, per_call,
        MULTI_CALLS_PER_TURN, SINGLE_CALLS_PER_TURN,
    )  # fmt: skip
    # The phase and the repeats are not part of the checkpoint's identity: a routing phase and a
    # later paired phase share one checkpoint, and more repeats only add units.
    meta = {"provider": args.provider, "model": name}
    try:
        checkpoint = groq_run.Checkpoint.open(state_dir, meta)
    except groq_run.CheckpointMismatch as exc:
        print(exc, file=sys.stderr)
        return 2
    todo = [u for u in units if not checkpoint.done(u)]
    for line in groq_run.format_plan(
        model=name,
        units=todo,
        done=len(units) - len(todo),
        token_budget=args.daily_token_budget,
        request_budget=args.daily_request_budget,
        per_call=per_call,
        limits=args.provider == "groq",
    ):
        _say(line)
    _say(
        f"Each request times out after {args.request_timeout_s:g} s and is retried up to 5 "
        f"attempts; one request at a time. The run stops after {_minutes(args.max_minutes)}. "
        f"Checkpoint: {checkpoint.path}"
    )
    stop = groq_run.execute(
        model=model,
        stats=stats,
        checkpoint=checkpoint,
        units=units,
        cases=by_id,
        token_budget=args.daily_token_budget,
        request_budget=args.daily_request_budget,
        utc_now=utc_now,
        progress=lambda text: _say(
            f"[progress] {text} | failed {stats.failed} | elapsed {stats.elapsed_s():.0f} s"
        ),
        after_routing=lambda: _write_routing_report(args, name, cases, checkpoint),
    )
    run = RunSummary()
    run.outcomes = _routing_outcomes(cases, checkpoint)
    for _, saved in sorted(checkpoint.paired.items()):
        run.pairs.extend(PairedTurn(**p) for p in saved["pairs"])
        run.errors.extend(saved["errors"])
    counts = checkpoint.totals()
    counts = {k: (round(v, 3) if isinstance(v, float) else int(v)) for k, v in counts.items()}
    if stop is not None and stop.reason == "time_limit":
        stats.limit_hit = True
    return run, stop, counts, checkpoint.days


def _routing_outcomes(
    cases: Sequence[RoutingCase], checkpoint: groq_run.Checkpoint
) -> list[RoutingOutcome]:
    return [
        RoutingOutcome(case, **_outcome_fields(checkpoint.routing[case.id]))
        for case in cases
        if case.id in checkpoint.routing
    ]


def _write_routing_report(
    args: argparse.Namespace,
    name: str,
    cases: Sequence[RoutingCase],
    checkpoint: groq_run.Checkpoint,
) -> None:
    """The routing accuracy, written as soon as the routing phase is whole and before any paired
    turn starts. It decides nothing: latency and tokens are not measured yet."""
    outcomes = _routing_outcomes(cases, checkpoint)
    if not outcomes:
        return
    failed = sum(o.error is not None for o in outcomes)
    report = evaluate(
        routing=routing_accuracy(outcomes), hop_p50=None, hop_p95=None, token_ratio=None
    )
    notes = [
        f"Routing phase only. Provider `{args.provider}`, model `{name}`: {len(outcomes)} of "
        f"{len(cases)} routing cases ({failed} failed calls counted as misses). The paired turns "
        "have not run yet, so latency and tokens are not measured."
    ]
    basis = NVIDIA_PROVISIONAL_BASIS if args.provider == "nvidia" else GROQ_PROVISIONAL_BASIS
    text = render_report(report, notes, provisional=basis, rerun=RERUN_COMMAND)
    _say(f"Routing phase complete: accuracy {routing_accuracy(outcomes) * 100:.1f}% "
         f"({len(outcomes)} cases). Report written before any paired turn.")  # fmt: skip
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "routing-report.md").write_text(text)
    else:
        _say(text)


def _outcome_fields(saved: dict[str, Any]) -> dict[str, Any]:
    keys = (
        "got",
        "error",
        "tokens",
        "latency_s",
        "backoff_s",
        "timeouts",
        "timeout_wait_s",
        "timed_out",
    )
    return {key: saved[key] for key in keys}


if __name__ == "__main__":
    raise SystemExit(main())
