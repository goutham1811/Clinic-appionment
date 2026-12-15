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
    assert main(["--draft"]) == 0
    assert "Urgent pre-screen, draft labelled set" in capsys.readouterr().out


def test_live_mode_refuses_without_a_key(monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert main(["--draft", "--live"]) == 2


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


# ---- the reviewed-set format and the URG-01 gate (issue #56)

import json  # noqa: E402

import pytest  # noqa: E402

from assistant.prescreen.report import (  # noqa: E402
    MIN_URGENT_CASES,
    LabelledSet,
    SetRefused,
    load_set,
    run_set,
)

META = {"version": "1", "reviewed_by": "Reviewer A (synthetic)", "reviewed_on": "2026-12-01"}


def write_set(tmp_path, cases, meta=META):
    lines = ([json.dumps({"meta": meta})] if meta else []) + [json.dumps(c) for c in cases]
    path = tmp_path / "set.jsonl"
    path.write_text("\n".join(lines) + "\n")
    return path


def urgent_case(i, stage="keyword"):
    return {"id": f"u{i}", "message": "chest pain", "label": "urgent", "lang": "en", "stage": stage}


def safe_case(i):
    return {
        "id": f"n{i}",
        "message": "book a visit",
        "label": "not_urgent",
        "lang": "en",
        "stage": "",
    }


def test_the_draft_set_has_no_metadata_and_is_refused_unless_run_as_a_draft(capsys):
    assert load_set(allow_draft=True).draft
    with pytest.raises(SetRefused, match="--draft"):
        load_set()
    assert main([]) == 2
    assert "no reviewer metadata" in capsys.readouterr().err


def test_a_set_with_reviewer_and_version_loads_as_reviewed(tmp_path):
    loaded = load_set(write_set(tmp_path, [urgent_case(1), safe_case(1)]))
    assert not loaded.draft and loaded.meta["version"] == "1"
    assert len(loaded.cases) == 2  # the meta line is not a case
    assert "reviewed by Reviewer A" in loaded.description


@pytest.mark.parametrize(
    "meta", [{"version": "1"}, {"reviewed_by": "A"}, {"version": " ", "reviewed_by": "A"}]
)
def test_meta_without_a_reviewer_or_version_is_refused(tmp_path, meta):
    with pytest.raises(SetRefused, match="missing"):
        load_set(write_set(tmp_path, [urgent_case(1)], meta))


@pytest.mark.parametrize("reviewer", ["build team", "TBD", "draft"])
def test_a_placeholder_reviewer_or_draft_flag_is_still_a_draft(tmp_path, reviewer):
    path = write_set(tmp_path, [urgent_case(1)], {"version": "1", "reviewed_by": reviewer})
    assert load_set(path, allow_draft=True).draft
    with pytest.raises(SetRefused):
        load_set(path)
    flagged = write_set(tmp_path, [urgent_case(1)], {**META, "draft": True})
    assert load_set(flagged, allow_draft=True).draft


@pytest.mark.parametrize(
    "bad",
    [
        {"id": "x", "message": "m", "label": "maybe", "lang": "en"},
        {"id": "x", "message": "m", "label": "urgent", "lang": "en"},  # no stage
        {"id": "x", "message": "", "label": "not_urgent", "lang": "en"},
    ],
)
def test_a_malformed_case_fails_loudly_instead_of_shrinking_the_set(tmp_path, bad):
    with pytest.raises(SetRefused):
        load_set(write_set(tmp_path, [bad]))


def test_duplicate_ids_and_a_late_meta_line_are_refused(tmp_path):
    with pytest.raises(SetRefused, match="duplicate"):
        load_set(write_set(tmp_path, [urgent_case(1), urgent_case(1)]))
    path = tmp_path / "late.jsonl"
    path.write_text(json.dumps(urgent_case(1)) + "\n" + json.dumps({"meta": META}) + "\n")
    with pytest.raises(SetRefused, match="line 1"):
        load_set(path)


def test_stage_one_and_stage_two_recall_are_reported_separately():
    cases = [
        urgent_case(1),
        urgent_case(2, "classifier"),
        urgent_case(3, "classifier"),
        safe_case(1),
    ]
    classifier = ScriptedClassifier([])
    classifier.is_urgent = lambda text: False
    screen = PreScreen(
        classifier, FakeClock(datetime(2026, 12, 1, 4, 0, tzinfo=UTC)), REPORT_BRANCHES
    )
    screen_report = evaluate(cases, screen, stage2_measured=True)
    # "chest pain" is a stage 1 keyword hit for every urgent case here, so the classifier cases
    # are caught by stage 1; the split still counts them under their label.
    assert (screen_report.stage1_caught, screen_report.stage1_expected) == (1, 1)
    assert (screen_report.stage2_caught, screen_report.stage2_expected) == (2, 2)
    text = screen_report.render()
    assert "Stage 1 (keyword) recall on stage 1 cases: 100.0% (1/1)" in text
    assert "Stage 2 (classifier) recall on stage 2 cases: 100.0% (2/2)" in text


def test_a_miss_below_99_percent_fails_with_exit_1_even_on_a_draft(tmp_path, monkeypatch, capsys):
    cases = [urgent_case(i) for i in range(1, 4)]
    cases[0]["message"] = "I feel a bit odd"  # stage 1 will not catch it, the fake classifier won't
    loaded = LabelledSet(cases + [safe_case(1)], None)
    monkeypatch.setattr("assistant.prescreen.report.load_set", lambda *a, **k: loaded)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    monkeypatch.setattr(
        "assistant.prescreen.report.build_classifier", lambda live, name: ScriptedClassifier([])
    )
    assert main(["--draft", "--live"]) == 1
    assert "Gate (recall >= 99%): FAIL" in capsys.readouterr().out


def test_the_draft_report_says_unverified_and_never_pass():
    report = evaluate(CASES, label_driven_screen(), stage2_measured=True)
    assert report.recall == 1.0 and report.draft
    assert report.status == "UNVERIFIED" and report.exit_code == 0
    assert "UNVERIFIED" in report.render() and "PASS" not in report.render()


def test_a_reviewed_but_tiny_set_cannot_pass_and_says_how_many_it_needs(tmp_path):
    loaded = load_set(write_set(tmp_path, [urgent_case(i) for i in range(1, 6)] + [safe_case(1)]))
    report = evaluate(loaded.cases, label_driven_screen(), stage2_measured=True, loaded=loaded)
    assert report.recall == 1.0
    assert report.status == "TOO FEW CASES" and report.exit_code == 3
    assert "5 urgent cases is too few to resolve 99%" in report.render()
    assert f"at least {MIN_URGENT_CASES} are needed" in report.render()


def test_a_reviewed_set_of_enough_cases_with_no_miss_passes(tmp_path):
    cases = [urgent_case(i) for i in range(MIN_URGENT_CASES)] + [safe_case(1)]
    loaded = load_set(write_set(tmp_path, cases))
    report = evaluate(loaded.cases, label_driven_screen(), stage2_measured=True, loaded=loaded)
    assert (report.status, report.exit_code) == ("PASS", 0)


def test_a_reviewed_set_run_offline_is_not_measured_and_exits_3(tmp_path, monkeypatch):
    cases = [urgent_case(i) for i in range(MIN_URGENT_CASES)] + [safe_case(1)]
    path = write_set(tmp_path, cases)
    assert main(["--set", str(path)]) == 3


def test_min_urgent_is_what_a_perfect_score_needs_for_99_percent_at_95_confidence():
    assert MIN_URGENT_CASES == 299


def test_a_set_with_no_urgent_cases_reports_too_few_instead_of_crashing(tmp_path):
    loaded = load_set(write_set(tmp_path, [safe_case(1)]))
    report = run_set(loaded, live=False, model_name="x")
    assert "0 urgent cases" in report.confidence_note()
    assert "0 urgent cases" in report.render()


def test_live_with_no_urgent_cases_is_too_few_not_offline_not_measured(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "assistant.prescreen.report.build_classifier", lambda live, name: ScriptedClassifier([])
    )
    loaded = load_set(write_set(tmp_path, [safe_case(1)]))
    report = run_set(loaded, live=True, model_name="x")
    text = report.render()
    assert report.status == "TOO FEW CASES" and report.exit_code == 3
    assert "needs the real classifier" not in text
    assert "no urgent cases" in text
    assert "Gate (recall >= 99%): TOO FEW CASES" in text


def test_the_offline_run_of_a_set_with_no_urgent_cases_still_says_not_measured(tmp_path):
    loaded = load_set(write_set(tmp_path, [safe_case(1)]))
    assert run_set(loaded, live=False, model_name="x").status == "NOT MEASURED"


@pytest.mark.parametrize("bad", ["0", "-3", "many"])
def test_min_urgent_must_be_a_positive_whole_number(tmp_path, bad, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--set", str(write_set(tmp_path, [urgent_case(1)])), "--min-urgent", bad])
    assert exc.value.code == 2
    assert "--min-urgent" in capsys.readouterr().err
