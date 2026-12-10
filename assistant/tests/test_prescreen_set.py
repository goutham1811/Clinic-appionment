"""The draft labelled set: false positives measured and reported, latency reported.

URG-08, URG-10. The set is a draft; the clinician-reviewed set and the 99% recall gate (URG-01)
belong to the launch-gates slice. The classifier here is a fake that answers from the labels, so
this checks stage 1 against its labels and the report's arithmetic, not model quality.
"""

from datetime import UTC, datetime

from assistant.clock import FakeClock
from assistant.prescreen import PreScreen, ScriptedClassifier
from assistant.prescreen.report import (
    REPORT_BRANCHES,
    SetReport,
    evaluate,
    load_cases,
    main,
    percentile,
)

CASES = load_cases()
URGENT_TEXT = {c["message"] for c in CASES if c["label"] == "urgent"}


def label_driven_screen():
    classifier = ScriptedClassifier([])
    classifier.is_urgent = lambda text: text in URGENT_TEXT  # a fake verdict from the labels
    return PreScreen(
        classifier, FakeClock(datetime(2026, 12, 1, 4, 0, tzinfo=UTC)), REPORT_BRANCHES
    )


def test_the_draft_set_covers_english_and_hinglish_urgent_and_not_urgent():
    kinds = {(c["label"], c["lang"], c["stage"] or None) for c in CASES}
    assert {
        ("urgent", "en", "keyword"),
        ("urgent", "hinglish", "keyword"),
        ("urgent", "en", "classifier"),
        ("urgent", "hinglish", "classifier"),
        ("not_urgent", "en", None),
        ("not_urgent", "hinglish", None),
    } <= kinds


def test_stage_one_catches_every_message_the_set_expects_it_to_catch():
    report = evaluate(CASES, label_driven_screen(), stage2_measured=True)
    assert report.stage1_expected > 40
    assert report.stage1_recall == 1.0


def test_urg_08_false_positives_are_measured_and_reported():
    report = evaluate(CASES, label_driven_screen(), stage2_measured=True)
    non_urgent = [c for c in CASES if c["label"] == "not_urgent"]
    assert report.non_urgent_total == len(non_urgent)
    assert set(report.false_positives) <= {c["id"] for c in non_urgent}
    text = report.render()
    assert f"False positives: {len(report.false_positives)} of {len(non_urgent)}" in text
    assert report.false_positives == []  # the draft set: tolerated in principle, none today


def test_with_the_label_driven_classifier_every_urgent_message_is_caught():
    report = evaluate(CASES, label_driven_screen(), stage2_measured=True)
    assert report.recall == 1.0


def test_urg_10_latency_is_measured_per_message_and_reported():
    report = evaluate(CASES, label_driven_screen(), stage2_measured=True)
    assert len(report.latencies_s) == len(CASES)
    assert "Latency per message: p50" in report.render()


def test_offline_the_report_says_stage_two_is_not_measured():
    classifier = ScriptedClassifier([])
    screen = PreScreen(
        classifier, FakeClock(datetime(2026, 12, 1, 4, 0, tzinfo=UTC)), REPORT_BRANCHES
    )
    report = evaluate(CASES, screen, stage2_measured=False)
    assert report.recall is None
    assert "not measured" in report.render()


def test_percentile_is_nearest_rank():
    assert percentile([1, 2, 3, 4], 50) == 2
    assert percentile([1, 2, 3, 4], 95) == 4
    assert isinstance(SetReport(stage2_measured=False), SetReport)


def test_the_command_prints_the_report(capsys):
    assert main([]) == 0
    assert "Urgent pre-screen, draft labelled set" in capsys.readouterr().out


def test_live_mode_refuses_without_a_key(monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main(["--live"]) == 2


def test_a_live_classifier_that_errors_or_times_out_counts_as_unscreened_not_a_miss():
    urgent = [c for c in CASES if c["label"] == "urgent"]
    cases = [
        next(c for c in urgent if c["stage"] == "keyword"),
        *[c for c in urgent if c["stage"] != "keyword"][:2],
        next(c for c in CASES if c["label"] == "not_urgent"),
    ]
    classifier = ScriptedClassifier([RuntimeError("down")] * 4)
    screen = PreScreen(
        classifier, FakeClock(datetime(2026, 12, 1, 4, 0, tzinfo=UTC)), REPORT_BRANCHES
    )

    report = evaluate(cases, screen, stage2_measured=True)

    assert report.unscreened >= 2 and report.urgent_caught == 1  # only the stage 1 case
    assert "Unscreened (classifier timed out or errored): 2" in report.render()
