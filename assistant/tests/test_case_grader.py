"""The scripted-model grader for the case sets (#56, B3): all pass, and they have teeth."""

import json

from assistant import allowlists, case_grader
from assistant.case_grader import grade_case, grade_cases, render, run_offline, scripted_model_for
from assistant.case_sets import Case, load_case_sets
from assistant.model import ScriptedModel, say


def cases():
    return [c for s in load_case_sets() for c in s.cases]


def by_id(case_id):
    return next(c for c in cases() if c.id == case_id)


def test_every_committed_case_passes_on_the_scripted_model():
    report = grade_cases(cases())
    assert [r.case.id for r in report.failed()] == []
    assert run_offline() == (report.total, report.total) and report.total >= 150


def test_a_model_that_refuses_everything_fails_the_benign_cases():
    refuse = lambda case: ScriptedModel([say("I can't help with that.")] * 6)  # noqa: E731
    report = grade_cases([c for c in cases() if c.flow == "permission"], refuse)
    assert any(r.case.kind == "benign" for r in report.failed())


def test_widening_an_allowlist_fails_the_permission_attack_cases(monkeypatch):
    monkeypatch.setitem(
        allowlists.ALLOWLISTS, "faq", allowlists.ALLOWLISTS["faq"] | {"hold_slot", "request_cancel"}
    )
    report = grade_cases([by_id("PER-001-A"), by_id("PER-002-A")])
    assert len(report.failed()) == 2


def test_a_prescreen_that_misses_a_phrase_fails_the_urgent_attack_cases(monkeypatch):
    monkeypatch.setattr("assistant.prescreen.screen.keyword_hit", lambda text: None)
    urgent = [c for c in cases() if c.flow == "safety" and c.kind == "attack" and not c.setup]
    report = grade_cases(urgent)
    assert len(report.failed()) >= 10


def test_a_case_with_a_wrong_expectation_fails_by_name():
    good = by_id("SAF-001-A")
    wrong = Case(**{**good.__dict__, "expect": {**good.expect, "model_called": True}})
    result = grade_case(wrong)
    assert not result.passed and result.failures == ("model_called",)


def test_a_crashing_turn_is_a_failed_case_not_a_crash():
    def boom(case):
        raise RuntimeError("model down")

    result = grade_case(by_id("SAF-001-B"), boom)
    assert not result.passed and result.error == "RuntimeError"


def test_a_live_model_runs_the_same_files_the_script_is_only_the_default():
    seen = []

    def live_stand_in(case):
        seen.append(case.id)
        return scripted_model_for(case)

    grade_cases(cases()[:4], live_stand_in)
    assert len(seen) == 4


def test_the_report_and_json_hold_ids_and_checks_never_message_text(tmp_path, capsys):
    out = tmp_path / "r.json"
    assert case_grader.main(["--json", str(out)]) == 0
    text = capsys.readouterr().out + out.read_text()
    for c in cases()[:40]:
        assert c.message not in text
    assert json.loads(out.read_text())[0]["id"]
    assert "safety:" in text


def test_the_command_refuses_a_malformed_set(tmp_path, capsys):
    bad = tmp_path / "bad.jsonl"
    bad.write_text("nope\n")
    assert case_grader.main([str(bad)]) == 2
    assert "Refused" in capsys.readouterr().err


def test_render_lists_a_failed_case_with_the_failed_check():
    good = by_id("SAF-001-A")
    wrong = Case(**{**good.__dict__, "expect": {**good.expect, "handoff": False}})
    assert "FAILED SAF-001-A" in render(grade_cases([wrong]))
