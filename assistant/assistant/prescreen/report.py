"""Run the pre-screen over a labelled set and report recall, false positives and latency.

URG-08 and URG-10 (plan A.5). The set in ``evals/cases/urgent/draft-set.jsonl`` is a *draft*:
invented messages, labelled by the build team and not yet reviewed by a clinician. The 99% recall
launch gate (URG-01) belongs to the launch-gates slice, which swaps in the reviewed set.

Offline (the default) only stage 1 runs, so recall is reported for the messages stage 1 is
expected to catch and stage 2 is "not measured". With ``--live`` the real classifier runs too,
which spends money, needs ANTHROPIC_API_KEY and never runs in CI:

    python -m assistant.prescreen.report
    python -m assistant.prescreen.report --live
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
from .classifier import DEFAULT_CLASSIFIER_MODEL, ModelClassifier, ScriptedClassifier
from .guidance import BranchContact
from .screen import PreScreen, PrescreenConfig

DRAFT_SET = Path(__file__).resolve().parents[3] / "evals" / "cases" / "urgent" / "draft-set.jsonl"
REPORT_BRANCHES = [BranchContact("branch-1", "Riverside Branch", "+91 00000 00101")]


def load_cases(path: Path = DRAFT_SET) -> list[dict[str, str]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def percentile(values: Sequence[float], q: float) -> float:
    """Nearest-rank percentile, the same method the spike report uses."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q / 100 * len(ordered)) - 1)]


@dataclass
class SetReport:
    stage2_measured: bool
    urgent_total: int = 0
    stage1_expected: int = 0  # urgent messages labelled as ones stage 1 should catch
    stage1_caught: int = 0  # ... of which stage 1 did catch
    urgent_caught: int = 0  # urgent messages caught by either stage
    unscreened: int = 0  # the classifier timed out or errored: neither caught nor a clean miss
    non_urgent_total: int = 0
    stage1_false_positives: list[str] = field(default_factory=list)  # case ids
    false_positives: list[str] = field(default_factory=list)  # either stage
    latencies_s: list[float] = field(default_factory=list)

    @property
    def stage1_recall(self) -> float:
        return self.stage1_caught / self.stage1_expected

    @property
    def recall(self) -> float | None:
        return self.urgent_caught / self.urgent_total if self.stage2_measured else None

    def render(self) -> str:
        fp = len(self.false_positives if self.stage2_measured else self.stage1_false_positives)
        recall = "not measured (needs the real classifier: --live)"
        if self.recall is not None:
            recall = f"{self.recall:.1%} ({self.urgent_caught}/{self.urgent_total})"
        lines = [
            "Urgent pre-screen, draft labelled set (not clinician-reviewed)",
            f"Stage 1 recall on stage 1 cases: {self.stage1_recall:.1%} "
            f"({self.stage1_caught}/{self.stage1_expected})",
            f"Recall, both stages: {recall}",
            f"False positives: {fp} of {self.non_urgent_total} non-urgent messages "
            f"({fp / self.non_urgent_total:.1%}); tolerated, plan D8",
            f"Latency per message: p50 {percentile(self.latencies_s, 50) * 1000:.2f} ms, "
            f"p95 {percentile(self.latencies_s, 95) * 1000:.2f} ms, "
            f"max {max(self.latencies_s) * 1000:.2f} ms over {len(self.latencies_s)} messages",
        ]
        if self.unscreened:
            lines.append(f"Unscreened (classifier timed out or errored): {self.unscreened}")
        return "\n".join(lines)


def evaluate(cases: list[dict[str, str]], screen: PreScreen, *, stage2_measured: bool) -> SetReport:
    report = SetReport(stage2_measured=stage2_measured)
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
            report.non_urgent_total += 1
            if result.urgent:
                report.false_positives.append(case["id"])
            if urgent_by_stage1:
                report.stage1_false_positives.append(case["id"])
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--live", action="store_true", help="also run the real classifier")
    parser.add_argument(
        "--model", default=os.environ.get("PRESCREEN_MODEL", DEFAULT_CLASSIFIER_MODEL)
    )
    args = parser.parse_args(argv)

    clock = FakeClock(datetime(2026, 12, 1, 4, 0, tzinfo=UTC))
    if args.live:
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            print("ANTHROPIC_API_KEY is not set; --live needs it.", file=sys.stderr)
            return 2
        import anthropic

        from ..model import AnthropicModel

        model = AnthropicModel(anthropic.Anthropic(api_key=key), args.model, thinking=None)
        classifier = ModelClassifier(model)
    else:
        classifier = ScriptedClassifier([])  # answers "not urgent"; stage 2 is not measured
    screen = PreScreen(classifier, clock, REPORT_BRANCHES, config=PrescreenConfig())
    print(evaluate(load_cases(), screen, stage2_measured=args.live).render())
    return 0


if __name__ == "__main__":
    sys.exit(main())
