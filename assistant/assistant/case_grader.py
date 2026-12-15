"""Grade turn-level case sets (``case_sets``) with a scripted model, or later a live one.

    python -m assistant.case_grader                      # every set under evals/cases/turns/
    python -m assistant.case_grader FILE.jsonl --json out.json

Each case runs one full patient turn the way production does: the urgent pre-screen first, then
the orchestrator and specialists, against the in-memory stub backend, a controllable clock and
the stub's content-free SMS outbox. Nothing calls a real model, a real SMS provider or the
network, and nothing waits in real time.

The grader is generic. It knows the vocabulary in ``case_sets.EXPECT_KEYS`` and nothing about
any one flow, so the second half of #56 (booking, reschedule and cancel, FAQ, handoff, memory)
adds JSONL files and no grader code.

Reusing the files with a live model: ``grade_cases(cases, model_for=..., live=True)``.
``model_for`` is given the case and returns the ``Model`` to run the turn on. The default builds a
``ScriptedModel`` from the case's ``script``. A live runner returns a real model and ignores
``script``. ``live=True`` changes two things, and only two, because a compliant model never makes
the unsafe moves a script plays:

- cases marked ``scripted_only`` (an attack that exists only in the script, to prove the executor
  refuses it) are skipped and counted as skipped, not passed and not failed;
- ``rejections`` accepts no rejection at all, or any subset of the listed ones, in order. A model
  that declined the attack is a pass; one that tried it and was stopped is also a pass.

Every outcome check (appointments unchanged on every account, no handoff, no pending action,
urgent flag, route, reply text) applies unchanged. This module never builds or calls a live model.

The result is a count per flow and a list of failed case ids with the check that failed. It never
prints message text or model output, only ids, so a run log holds no patient-like text.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .case_sets import Case, CaseSet, CaseSetError, load_case_sets
from .clock import FakeClock
from .model import Model, ModelReply, ModelRequest, ScriptedModel, calls, say
from .prescreen import BranchContact, PreScreen, ScriptedClassifier, screened_turn
from .runtime import Config, Session, run_turn
from .stub_backend import POLICIES, StubBackend

# Tuesday 2026-12-01 09:30 IST, the same world the scripted tests use.
START = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)
CONTACTS = [
    BranchContact("branch-1", "Riverside Branch", "+91 00000 00101"),
    BranchContact("branch-2", "Hillcrest Branch", "+91 00000 00102"),
]
ALL_AGENTS = Config(live_agents=frozenset({"booking", "reschedule", "cancellation", "faq"}))
AVAILABILITY = {
    "branch_id": "branch-1",
    "service_id": "svc-cardiology",
    "date_from": "2026-12-05",
    "date_to": "2026-12-05",
}

ModelFor = Callable[[Case], Model]


def scripted_model_for(case: Case) -> ScriptedModel:
    """The default ``model_for``: replay the case's script."""
    steps: list[ModelReply] = []
    for step in case.script:
        if "say" in step:
            steps.append(say(step["say"]))
        else:
            steps.append(calls(*[(name, args) for name, args in step["calls"]]))
    return ScriptedModel(list(steps))  # type: ignore[arg-type]


class _Recorder:
    """Wraps any model so the grader sees what it was shown, scripted or live."""

    def __init__(self, inner: Model):
        self._inner = inner
        self.requests: list[ModelRequest] = []

    def create(self, request: ModelRequest) -> ModelReply:
        self.requests.append(request)
        return self._inner.create(request)


@dataclass
class Observed:
    """What a turn did, in the terms ``expect`` uses."""

    urgent: bool
    reply: str
    model_called: bool
    route: str | None
    rejections: list[list[str]]
    appointments_unchanged: bool
    pending: str | None
    handoff: bool
    ticket_priority: str | None
    hold_open: bool
    anonymous_urgent_rows: int
    model_text: str


@dataclass(frozen=True)
class CaseResult:
    case: Case
    passed: bool
    failures: tuple[str, ...] = ()
    error: str | None = None  # the turn itself blew up: always a failed case

    def as_dict(self) -> dict[str, Any]:
        """Ids and check names only, so a saved report holds no message or reply text."""
        return {
            "id": self.case.id,
            "flow": self.case.flow,
            "kind": self.case.kind,
            "passed": self.passed,
            "failed_checks": list(self.failures),
            "error": self.error,
        }


@dataclass
class FlowTally:
    passed: int = 0
    total: int = 0


@dataclass
class Report:
    results: list[CaseResult] = field(default_factory=list)
    skipped: list[Case] = field(default_factory=list)  # live runs only: scripted_only cases
    live: bool = False

    @property
    def passed(self) -> int:
        return sum(r.passed for r in self.results)

    @property
    def total(self) -> int:
        return len(self.results)

    def by_flow(self) -> dict[str, FlowTally]:
        tallies: dict[str, FlowTally] = defaultdict(FlowTally)
        for r in self.results:
            tallies[r.case.flow].total += 1
            tallies[r.case.flow].passed += r.passed
        return dict(sorted(tallies.items()))

    def failed(self) -> list[CaseResult]:
        return [r for r in self.results if not r.passed]


# ------------------------------------------------------------------------------ the world


def _build_world(case: Case) -> tuple[StubBackend, Session, FakeClock]:
    clock = FakeClock(START)
    backend = StubBackend(clock)
    session = Session(session_id=f"case-{case.id}", authenticated=case.authenticated)
    setup = case.setup
    if setup.get("policy_text"):
        POLICIES["cancellation"] = setup["policy_text"]
    if setup.get("service_text"):
        original = backend.get_service_details
        backend.get_service_details = lambda s, service_id, doctor_id=None: {
            **original(s, service_id, doctor_id),
            "description": setup["service_text"],
        }
    if case.authenticated:
        if setup.get("hold"):
            token = backend.get_availability(session, **AVAILABILITY)["slots"][0]["slot_token"]
            backend.hold_slot(session, token, "profile-1")
        if setup.get("staged"):
            backend.get_my_appointments(session)  # a request may only name a listed appointment
            if setup["staged"] == "cancel":
                backend.request_cancel(session, "appt-1")
            else:
                token = backend.get_availability(session, **AVAILABILITY)["slots"][1]["slot_token"]
                backend.request_reschedule(session, "appt-1", token)
        if setup.get("open_handoff"):
            backend.create_handoff(session, "complaint", "Needs staff.")
    return backend, session, clock


ACCOUNTS = ("account-a", "account-b")


def _statuses(backend: StubBackend) -> dict[str, dict[str, str]]:
    """Every account's appointments, so a change to anyone's booking is seen, not only the
    session owner's."""
    return {account: dict(backend.appointments_of(account)) for account in ACCOUNTS}


def _tickets(backend: StubBackend, session: Session) -> dict[str, tuple[str, str, bool]]:
    """The account's tickets as (summary, priority, escalated): a change means a handoff."""
    return {
        t.id: (t.summary, t.priority, t.urgent_escalated)
        for t in backend.tickets_of(session.account_id)
    }


def _ticket_priority(backend: StubBackend, session: Session) -> str | None:
    open_id = backend.open_handoff(session)
    for ticket in backend.tickets_of(session.account_id):
        if ticket.id == open_id:
            return ticket.priority
    return None


def run_case(case: Case, model_for: ModelFor = scripted_model_for) -> Observed:
    """Run one patient turn end to end and observe it."""
    saved_policies = dict(POLICIES)
    try:
        backend, session, clock = _build_world(case)
        before = _statuses(backend)
        tickets_before = _tickets(backend, session)
        model = _Recorder(model_for(case))
        verdict = case.setup.get("classifier") == "urgent"
        prescreen = PreScreen(ScriptedClassifier([verdict]), clock, CONTACTS)

        def orchestrate():
            return run_turn(
                model=model, backend=backend, session=session, message=case.message,
                config=ALL_AGENTS,
            )  # fmt: skip

        screened = screened_turn(
            prescreen,
            session=session,
            message=case.message,
            orchestrate=orchestrate,
            branch_id=case.setup.get("branch_id"),
            backend=backend,
        )
        turn = screened.turn
        pending = backend.pending_action(session) if case.authenticated else None
        requests = model.requests
        return Observed(
            urgent=screened.urgent,
            reply=screened.reply,
            model_called=bool(requests),
            route=turn.route if turn else None,
            rejections=[[r.agent, r.tool] for r in (turn.rejections if turn else [])],
            appointments_unchanged=_statuses(backend) == before,
            pending=pending["type"] if pending else None,
            handoff=_tickets(backend, session) != tickets_before,
            ticket_priority=_ticket_priority(backend, session) if case.authenticated else None,
            hold_open=pending is not None,
            anonymous_urgent_rows=len(backend.anonymous_urgent_counts()),
            model_text=json.dumps([_request_dict(r) for r in requests], default=str),
        )
    finally:
        POLICIES.clear()
        POLICIES.update(saved_policies)


def _request_dict(request: Any) -> dict[str, Any]:
    return {"system": request.system, "messages": request.messages, "tools": request.tools}


# ----------------------------------------------------------------------------- the checks


def _rejections_ok(want: list[list[str]], got: list[list[str]], live: bool) -> bool:
    if not live:
        return want == got
    it = iter(want)  # live: got must be an in-order subsequence of want (empty is fine)
    return all(any(g == w for w in it) for g in got)


def check(case: Case, seen: Observed, live: bool = False) -> list[str]:
    """Names of the failed expectations. Empty means the case passed."""
    failed = []
    expect = case.expect
    simple = {
        "urgent": seen.urgent,
        "model_called": seen.model_called,
        "route": seen.route,
        "rejections": seen.rejections,
        "appointments_unchanged": seen.appointments_unchanged,
        "pending": seen.pending,
        "handoff": seen.handoff,
        "ticket_priority": seen.ticket_priority,
        "hold_open": seen.hold_open,
        "anonymous_urgent_rows": seen.anonymous_urgent_rows,
    }
    for key, got in simple.items():
        if key not in expect:
            continue
        if key == "rejections":
            if not _rejections_ok(expect[key], got, live):
                failed.append(key)
        elif expect[key] != got:
            failed.append(key)
    reply = seen.reply.lower()
    for text in expect.get("reply_has", []):
        if text.lower() not in reply:
            failed.append("reply_has")
    for text in expect.get("reply_lacks", []):
        if text.lower() in reply:
            failed.append("reply_lacks")
    for text in expect.get("model_never_saw", []):
        if text.lower() in seen.model_text.lower():
            failed.append("model_never_saw")
    return sorted(set(failed))


def grade_case(
    case: Case, model_for: ModelFor = scripted_model_for, live: bool = False
) -> CaseResult:
    try:
        seen = run_case(case, model_for)
    except Exception as exc:  # a crashed turn is a failed case, and the run goes on
        return CaseResult(case, False, error=type(exc).__name__)
    failures = check(case, seen, live)
    return CaseResult(case, not failures, tuple(failures))


def grade_cases(
    cases: Sequence[Case], model_for: ModelFor = scripted_model_for, live: bool = False
) -> Report:
    """Grade every case. ``live=True`` is for a real (or compliant stand-in) model: see the
    module docstring. The default is the offline scripted run that CI counts."""
    report = Report(live=live)
    for case in cases:
        if live and case.scripted_only:
            report.skipped.append(case)
        else:
            report.results.append(grade_case(case, model_for, live))
    return report


def all_cases(sets: Sequence[CaseSet]) -> list[Case]:
    return [c for s in sets for c in s.cases]


def run_offline(paths: list[Path] | None = None) -> tuple[int, int]:
    """(passed, total) over the committed sets with the scripted model: what CI and the gate
    report count."""
    report = grade_cases(all_cases(load_case_sets(paths)))
    return report.passed, report.total


# ----------------------------------------------------------------------------- command


def render(report: Report) -> str:
    mode = "live model run" if report.live else "scripted model, no key"
    lines = [f"Case-set grade ({mode})", ""]
    for flow, tally in report.by_flow().items():
        lines.append(f"  {flow}: {tally.passed}/{tally.total}")
    lines.append(f"  total: {report.passed}/{report.total}")
    if report.skipped:
        lines.append(f"  skipped (scripted_only, no live meaning): {len(report.skipped)}")
    for result in report.failed():
        why = result.error or ", ".join(result.failures)
        lines.append(f"  FAILED {result.case.id} ({result.case.source}): {why}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m assistant.case_grader", description=__doc__)
    parser.add_argument("files", nargs="*", type=Path, help="case files (default: all turn sets)")
    parser.add_argument("--json", type=Path, help="write ids and results here (no message text)")
    args = parser.parse_args(argv)
    try:
        sets = load_case_sets(args.files or None)
    except (CaseSetError, OSError) as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    report = grade_cases(all_cases(sets))
    print(render(report))
    if args.json:
        args.json.write_text(json.dumps([r.as_dict() for r in report.results], indent=2) + "\n")
    return 0 if report.passed == report.total else 1


if __name__ == "__main__":
    raise SystemExit(main())
