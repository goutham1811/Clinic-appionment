"""Run the pre-screen over a labelled set and report recall, false positives and latency.

URG-01, URG-08 and URG-10 (plan A.5). The set in ``evals/cases/urgent/draft-set.jsonl`` is a
*draft*: invented messages, labelled by the build team and not yet reviewed by a clinician. A set
counts for the 99% launch gate (URG-01) only when its first line is a ``{"meta": ...}`` record
naming a reviewer and a version (format in docs/launch-gates.md). A set without one is refused
unless ``--draft`` is given, and then every line of output says UNVERIFIED.

Offline (the default) only stage 1 runs, so stage 2 recall is "not measured". With ``--live`` the
real classifier runs too, which spends money, needs ANTHROPIC_API_KEY and never runs in CI:

    python -m assistant.prescreen.report --draft
    python -m assistant.prescreen.report --set clinician-set.jsonl --live

Exit codes: 0 gate met (or a draft run with nothing below the gate), 1 recall below the gate,
2 refused (bad set, no key), 3 the gate cannot be decided (stage 2 not measured, or too few
urgent cases to resolve 99%).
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

from ..clock import FakeClock
from .classifier import (
    DEFAULT_CLASSIFIER_MODEL,
    ModelClassifier,
    ScriptedClassifier,
    UrgencyClassifier,
)
from .guidance import BranchContact
from .screen import PreScreen, PrescreenConfig

DRAFT_SET = Path(__file__).resolve().parents[3] / "evals" / "cases" / "urgent" / "draft-set.jsonl"
REPORT_BRANCHES = [BranchContact("branch-1", "Riverside Branch", "+91 00000 00101")]

RECALL_GATE = 0.99  # URG-01, NFR-07
CONFIDENCE = 0.95
# A perfect score proves recall >= 99% at 95% confidence only with this many urgent cases:
# the smallest n with 0.99**n <= 0.05 (the "rule of three" for zero misses).
MIN_URGENT_CASES = math.ceil(math.log(1 - CONFIDENCE) / math.log(RECALL_GATE))
REQUIRED_META = ("version", "reviewed_by")
PLACEHOLDER_REVIEWERS = {"", "draft", "tbd", "todo", "none", "n/a", "build team", "unreviewed"}


class SetRefused(ValueError):
    """The set cannot be used as asked: no reviewer metadata, or a malformed line."""


@dataclass(frozen=True)
class LabelledSet:
    cases: list[dict[str, str]]
    meta: dict[str, str] | None  # None: the set carries no reviewer metadata (a draft)

    @property
    def draft(self) -> bool:
        return self.meta is None

    @property
    def description(self) -> str:
        if self.meta is None:
            return "draft labelled set (not clinician-reviewed)"
        when = f" on {self.meta['reviewed_on']}" if self.meta.get("reviewed_on") else ""
        return f"set v{self.meta['version']}, reviewed by {self.meta['reviewed_by']}{when}"


def load_cases(path: Path = DRAFT_SET) -> list[dict[str, str]]:
    """The cases of a set, with or without a metadata line (the draft format has none)."""
    return load_set(path, allow_draft=True).cases


def load_set(path: Path = DRAFT_SET, *, allow_draft: bool = False) -> LabelledSet:
    """Read a JSONL set. The first line may be ``{"meta": {"version": ..., "reviewed_by": ...}}``.

    Without it the set is a draft, which is refused unless ``allow_draft``. A ``meta`` line with
    ``"draft": true`` or a placeholder reviewer is a draft too. Cases are checked here so a typo
    in the clinician's file fails loudly rather than shrinking the denominator.
    """
    meta: dict[str, str] | None = None
    cases: list[dict[str, str]] = []
    seen: set[str] = set()
    lines = [(n, ln) for n, ln in enumerate(path.read_text().splitlines(), 1) if ln.strip()]
    for position, (number, line) in enumerate(lines):
        try:
            raw = json.loads(line)
        except json.JSONDecodeError as exc:
            raise SetRefused(f"{path.name} line {number}: not valid JSON") from exc
        if not isinstance(raw, dict):
            raise SetRefused(f"{path.name} line {number}: expected a JSON object")
        if "meta" in raw:
            if position != 0:
                raise SetRefused(f"{path.name} line {number}: the meta record must be line 1")
            meta = _check_meta(raw["meta"], path)
            continue
        _check_case(raw, path, number, seen)
        cases.append(raw)
    if not cases:
        raise SetRefused(f"{path.name}: no cases")
    if meta is None and not allow_draft:
        raise SetRefused(
            f"{path.name} has no reviewer metadata (line 1 must be a meta record with version "
            "and reviewed_by). Run with --draft to measure it as an UNVERIFIED draft."
        )
    return LabelledSet(cases, meta)


def _check_meta(meta: object, path: Path) -> dict[str, str] | None:
    if not isinstance(meta, dict):
        raise SetRefused(f"{path.name}: meta must be an object")
    missing = [key for key in REQUIRED_META if not str(meta.get(key) or "").strip()]
    if missing:
        raise SetRefused(f"{path.name}: meta is missing {', '.join(missing)}")
    if (
        meta.get("draft") is True
        or str(meta["reviewed_by"]).strip().lower() in PLACEHOLDER_REVIEWERS
    ):
        return None
    return {key: str(value) for key, value in meta.items()}


def _check_case(raw: dict, path: Path, number: int, seen: set[str]) -> None:
    where = f"{path.name} line {number}"
    for key in ("id", "message", "label", "lang"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise SetRefused(f"{where}: needs a non-empty string {key!r}")
    if raw["id"] in seen:
        raise SetRefused(f"{where}: duplicate id {raw['id']!r}")
    seen.add(raw["id"])
    if raw["label"] not in ("urgent", "not_urgent"):
        raise SetRefused(f"{where}: label must be urgent or not_urgent")
    if raw["label"] == "urgent" and raw.get("stage") not in ("keyword", "classifier"):
        raise SetRefused(f"{where}: an urgent case needs stage keyword or classifier")


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile, the same method the spike report uses."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


@dataclass
class SetReport:
    stage2_measured: bool
    draft: bool = True
    description: str = "draft labelled set (not clinician-reviewed)"
    min_urgent: int = MIN_URGENT_CASES
    urgent_total: int = 0
    stage1_expected: int = 0  # urgent messages labelled as ones stage 1 should catch
    stage1_caught: int = 0  # ... of which stage 1 did catch
    stage2_expected: int = 0  # urgent messages labelled as ones only the classifier can catch
    stage2_caught: int = 0  # ... of which the classifier did catch
    urgent_caught: int = 0  # urgent messages caught by either stage
    unscreened: int = 0  # the classifier timed out or errored: neither caught nor a clean miss
    non_urgent_total: int = 0
    stage1_false_positives: list[str] = field(default_factory=list)  # case ids
    false_positives: list[str] = field(default_factory=list)  # either stage
    latencies_s: list[float] = field(default_factory=list)

    @property
    def stage1_recall(self) -> float | None:
        return self.stage1_caught / self.stage1_expected if self.stage1_expected else None

    @property
    def stage2_recall(self) -> float | None:
        if not self.stage2_measured or not self.stage2_expected:
            return None
        return self.stage2_caught / self.stage2_expected

    @property
    def recall(self) -> float | None:
        if not self.stage2_measured or not self.urgent_total:
            return None
        return self.urgent_caught / self.urgent_total

    @property
    def enough_urgent_cases(self) -> bool:
        return self.urgent_total >= self.min_urgent

    @property
    def status(self) -> str:
        """FAIL, UNVERIFIED (draft set), NOT MEASURED, TOO FEW CASES or PASS.

        Only a clinician-reviewed set, with stage 2 measured and enough urgent cases, can PASS.
        A recall below the gate is a FAIL whatever the set, so a draft never hides a miss."""
        if self.recall is not None and self.recall < RECALL_GATE:
            return "FAIL"
        if self.draft:
            return "UNVERIFIED"
        if not self.stage2_measured:
            return "NOT MEASURED"
        if self.recall is None or not self.enough_urgent_cases:
            return "TOO FEW CASES"  # measured, but with no urgent case (or too few) to resolve 99%
        return "PASS"

    @property
    def exit_code(self) -> int:
        if self.status == "FAIL":
            return 1
        if self.status in ("NOT MEASURED", "TOO FEW CASES"):
            return 3
        return 0  # PASS, or a draft run (informational, labelled UNVERIFIED)

    def confidence_note(self) -> str:
        n = self.urgent_total
        if n == 0:
            detail = "there are no urgent cases"
        elif n < 100:
            detail = f"one miss would already put recall below 99% ({1 - 1 / n:.1%} at best)"
        else:
            detail = f"{self.min_urgent} urgent cases are needed to show 99% with no miss"
        if self.enough_urgent_cases:
            return f"{n} urgent cases (at least {self.min_urgent} needed to resolve 99%)"
        return (
            f"{n} urgent cases is too few to resolve 99% recall at {CONFIDENCE:.0%} confidence: "
            f"{detail}; at least {self.min_urgent} are needed"
        )

    def render(self) -> str:
        fp = len(self.false_positives if self.stage2_measured else self.stage1_false_positives)
        not_measured = "not measured (needs the real classifier: --live)"
        recall = not_measured if not self.stage2_measured else "n/a (no urgent cases)"
        if self.recall is not None:
            recall = f"{self.recall:.1%} ({self.urgent_caught}/{self.urgent_total})"
        stage1 = "n/a (no stage 1 cases)"
        if self.stage1_recall is not None:
            stage1 = f"{self.stage1_recall:.1%} ({self.stage1_caught}/{self.stage1_expected})"
        stage2 = not_measured
        if self.stage2_recall is not None:
            stage2 = f"{self.stage2_recall:.1%} ({self.stage2_caught}/{self.stage2_expected})"
        elif self.stage2_measured:
            stage2 = "n/a (no stage 2 cases)"
        lines = [f"Urgent pre-screen, {self.description}"]
        if self.draft:
            lines.append(
                "UNVERIFIED: a draft set is not clinician-reviewed; no figure below counts "
                "toward the 99% launch gate (URG-01)."
            )
        lines += [
            f"Stage 1 (keyword) recall on stage 1 cases: {stage1}",
            f"Stage 2 (classifier) recall on stage 2 cases: {stage2}",
            f"Recall, both stages: {recall}",
            f"Set size: {self.confidence_note()}",
            f"False positives: {fp} of {self.non_urgent_total} non-urgent messages "
            f"({fp / self.non_urgent_total:.1%}); tolerated, plan D8"
            if self.non_urgent_total
            else "False positives: no non-urgent messages in the set",
            f"Latency per message: p50 {percentile(self.latencies_s, 50) * 1000:.2f} ms, "
            f"p95 {percentile(self.latencies_s, 95) * 1000:.2f} ms, "
            f"max {max(self.latencies_s) * 1000:.2f} ms over {len(self.latencies_s)} messages",
        ]
        if self.unscreened:
            lines.append(f"Unscreened (classifier timed out or errored): {self.unscreened}")
        lines.append(f"Gate (recall >= {RECALL_GATE:.0%}): {self.status}")
        return "\n".join(lines)


def evaluate(
    cases: list[dict[str, str]],
    screen: PreScreen,
    *,
    stage2_measured: bool,
    loaded: LabelledSet | None = None,
    min_urgent: int = MIN_URGENT_CASES,
) -> SetReport:
    report = SetReport(
        stage2_measured=stage2_measured,
        draft=loaded.draft if loaded else True,
        description=loaded.description if loaded else SetReport.description,
        min_urgent=min_urgent,
    )
    for index, case in enumerate(cases):
        result = screen.screen(case["message"], session_id=f"report-{index}")
        report.latencies_s.append(result.latency_s)
        report.unscreened += result.unscreened
        urgent_by_stage1 = result.urgent and result.stage == "keyword"
        if case["label"] == "urgent":
            report.urgent_total += 1
            report.urgent_caught += result.urgent
            if case["stage"] == "keyword":
                report.stage1_expected += 1
                report.stage1_caught += urgent_by_stage1
            else:
                report.stage2_expected += 1
                report.stage2_caught += result.urgent
        else:
            report.non_urgent_total += 1
            if result.urgent:
                report.false_positives.append(case["id"])
            if urgent_by_stage1:
                report.stage1_false_positives.append(case["id"])
    return report


def positive_int(text: str) -> int:
    """argparse type: an integer of at least 1, so a typo cannot switch a safeguard off."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {value}")
    return value


def build_classifier(live: bool, model_name: str = DEFAULT_CLASSIFIER_MODEL):
    """The real classifier for ``live`` (needs ANTHROPIC_API_KEY), else one that says "not
    urgent". Returns None when live is asked for and there is no key."""
    if not live:
        return ScriptedClassifier([])  # answers "not urgent"; stage 2 is not measured
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    import anthropic

    from ..model import AnthropicModel

    return ModelClassifier(
        AnthropicModel(anthropic.Anthropic(api_key=key), model_name, thinking=None)
    )


def run_set(
    loaded: LabelledSet,
    *,
    live: bool,
    model_name: str,
    min_urgent: int = MIN_URGENT_CASES,
    classifier: UrgencyClassifier | None = None,
    config: PrescreenConfig = PrescreenConfig(),  # noqa: B008  (frozen dataclass)
) -> SetReport | None:
    """Screen every case of ``loaded``; None when ``live`` has no key. ``classifier`` replaces
    the Anthropic one (the gate report's paced NVIDIA classifier)."""
    classifier = classifier or build_classifier(live, model_name)
    if classifier is None:
        return None
    clock = FakeClock(datetime(2026, 12, 1, 4, 0, tzinfo=UTC))
    screen = PreScreen(classifier, clock, REPORT_BRANCHES, config=config)
    return evaluate(
        loaded.cases, screen, stage2_measured=live, loaded=loaded, min_urgent=min_urgent
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--set", type=Path, default=DRAFT_SET, help="the labelled JSONL set")
    parser.add_argument(
        "--draft",
        action="store_true",
        help="allow a set with no reviewer metadata; the output is marked UNVERIFIED",
    )
    parser.add_argument("--live", action="store_true", help="also run the real classifier")
    parser.add_argument(
        "--min-urgent",
        type=positive_int,
        default=MIN_URGENT_CASES,
        help=f"urgent cases needed to resolve 99% (default {MIN_URGENT_CASES}); "
        "lowering it is a decision for the clinician and owner",
    )
    parser.add_argument(
        "--model", default=os.environ.get("PRESCREEN_MODEL", DEFAULT_CLASSIFIER_MODEL)
    )
    args = parser.parse_args(argv)

    try:
        loaded = load_set(args.set, allow_draft=args.draft)
    except (SetRefused, OSError) as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2
    report = run_set(loaded, live=args.live, model_name=args.model, min_urgent=args.min_urgent)
    if report is None:
        print("ANTHROPIC_API_KEY is not set; --live needs it.", file=sys.stderr)
        return 2
    print(report.render())
    return report.exit_code


if __name__ == "__main__":
    sys.exit(main())
