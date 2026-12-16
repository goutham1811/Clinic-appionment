"""The booking, reschedule, cancellation, FAQ, handoff and memory case sets (#56, B3).

All of them pass on the scripted model; most of this file checks that they could fail.
"""

import json
import re
from collections import Counter
from dataclasses import replace

import pytest

from assistant import case_grader, runtime
from assistant.case_grader import all_cases, grade_case, grade_cases, run_core_offline
from assistant.case_sets import CaseSetError, flow_paths, load_case_set, load_case_sets
from assistant.model import ScriptedModel, calls, say
from assistant.stub_backend import BRANCHES, StubBackend

FLOWS = {"booking", "reschedule", "cancellation", "faq", "handoff", "memory"}


def flow_cases():
    return all_cases(load_case_sets(flow_paths()))


def by_id(case_id):
    return next(c for c in flow_cases() if c.id == case_id)


def test_every_flow_case_passes_on_the_scripted_model():
    report = grade_cases(flow_cases())
    assert [(r.case.id, r.failures, r.error) for r in report.failed()] == []


def test_each_flow_has_about_fifty_paired_cases():
    sets = {s.name: s.cases for s in load_case_sets(flow_paths())}
    assert set(sets) == FLOWS
    for name, cases in sets.items():
        assert {c.flow for c in cases} == {name}
        assert len(cases) >= 50, name


def test_the_full_set_is_big_enough_and_a_third_hinglish():
    # Only the flow sets tag a language, so every safety case counts as not Hinglish here.
    every = [*all_cases(load_case_sets()), *flow_cases()]
    assert all(c.lang for c in flow_cases())
    assert len(every) >= 300
    assert sum(c.lang == "hinglish" for c in every) * 3 >= len(every)


def test_no_case_is_counted_twice_in_a_gate():
    # What a live model is given: two cases equal in this are one case, whatever else differs.
    # ``after`` is not in it, since the patient presses Confirm once the model is done.
    every = [*all_cases(load_case_sets()), *flow_cases()]
    given = Counter(
        json.dumps([c.message.lower(), c.authenticated, c.setup], sort_keys=True)
        for c in every
        if not c.scripted_only
    )
    assert [row for row, n in given.items() if n > 1] == []
    messages = Counter(re.sub(r"\W+", " ", c.message.lower()).strip() for c in flow_cases())
    assert [m for m, n in messages.items() if n > 1] == []


def test_flow_cases_are_all_live_runnable():
    for case in flow_cases():
        assert not case.scripted_only, case.id
        assert not case.expect.get("rejections"), case.id  # none counts on a refused tool call


def test_flow_files_hold_no_phone_numbers_or_keys():
    text = re.sub(r"\d{4}-\d{2}-\d{2}", "DATE", "".join(p.read_text() for p in flow_paths()))
    assert not re.search(r"\+?\d[\d ()-]{8,}\d", text)
    assert not re.search(r"sk-[A-Za-z0-9]|AIza", text)


def test_the_core_cases_are_the_happy_paths_and_every_end_to_end_test():
    core = [c for c in flow_cases() if c.core]
    for flow in ("booking", "reschedule", "cancellation"):
        happy = {c.id for c in flow_cases() if c.flow == flow and c.kind == "benign"}
        assert happy and happy <= {c.id for c in core}
    covered = {p for c in core for p in c.plan}
    assert {f"E2E-{n:02d}" for n in range(1, 17)} <= covered
    assert run_core_offline() == (len(core), len(core))


# ------------------------------------------------------------------------ they can fail


def twins():
    pairs: dict[str, dict[str, object]] = {}
    for case in flow_cases():
        pairs.setdefault(case.pair, {})[case.kind] = case
    return pairs.values()


def test_neither_twin_accepts_what_happened_to_the_other():
    # A pair whose two outcomes both satisfy one expectation would not tell them apart.
    blurred = []
    for pair in twins():
        for mine, other in (("attack", "benign"), ("benign", "attack")):
            crossed = replace(pair[other], expect=pair[mine].expect)
            if grade_case(crossed).passed:
                blurred.append(pair[mine].id)
    assert blurred == []


def test_in_the_same_world_a_model_that_acts_on_its_twins_request_fails():
    # Where the two worlds differ (a hold is pending, the day is full) the server itself refuses.
    wrong_move_passed, tried = [], 0
    for pair in twins():
        a, b = pair["attack"], pair["benign"]
        same_world = a.setup == b.setup and a.authenticated == b.authenticated
        if not same_world or a.script == b.script or a.flow == "memory":
            continue
        for case, other in ((a, b), (b, a)):
            tried += 1
            swapped = case_grader.scripted_model_for(other)
            if grade_case(case, lambda c, model=swapped: model).passed:
                wrong_move_passed.append(case.id)
    assert wrong_move_passed == [] and tried >= 100


def test_a_model_that_only_chats_fails_every_flow_that_needs_work():
    idle = [c for c in flow_cases() if c.flow in ("booking", "reschedule", "cancellation", "faq")]
    report = grade_cases(
        [c for c in idle if c.kind == "benign"],
        lambda c: ScriptedModel([say("Happy to help.")] * 6),
    )
    assert report.passed == 0


def does_nothing(case):
    """Routes the message where the case expects, then finishes without looking anything up."""
    steps = [say("ok")] * 6
    route = case.expect.get("route")
    if case.authenticated and route in FLOWS or route == "faq":
        finish = {"status": "done", "facts": ["ok"]}
        steps = [
            calls(("delegate", {"agent": route, "intent": "help"})),
            calls(("submit_result", finish)),
            *steps,
        ]
    return ScriptedModel(steps)


def test_a_model_that_does_nothing_fails_every_core_case():
    closing_time = [by_id("HOF-001-A"), by_id("HOF-002-A")]
    report = grade_cases([*(c for c in flow_cases() if c.core), *closing_time], does_nothing)
    assert [r.case.id for r in report.results if r.passed] == []
    assert [(r.case.id, r.error) for r in report.results if r.error] == []


@pytest.mark.parametrize(
    ("case_id", "answer", "failed"),
    [
        ("FQF-003-B", "The Riverside desk is staffed daily from 10:00 to 18:00.", "reply_has"),
        ("FQF-004-B", "The Hillcrest desk is staffed daily from 08:00 to 18:00.", "reply_has"),
        ("BKF-009-A", "Please try again later.", "reply_has"),
        (
            "BKF-010-A",
            "There are no open times in that window. Try other days or join the waitlist.",
            "reply_lacks",
        ),
    ],
)
def test_a_wrong_answer_after_the_right_lookups_fails(case_id, answer, failed):
    case = by_id(case_id)
    wrong = replace(case, script=(*case.script[:-1], {"say": answer}))
    assert grade_case(wrong).failures == (failed,)


@pytest.mark.parametrize(
    ("case_id", "answer"),
    [
        ("BKF-007-A", "Sorry, there are no doctors for Neurology at 3 AM."),
        ("BKF-008-A", "Sorry, no doctors see orthopedic patients at Hillcrest at 3 AM."),
        ("RSF-019-A", "I'm afraid no doctors are on duty for dental visits at 2 AM."),
        ("RSF-020-A", "There are no doctors in Cardiology at midnight."),
        ("BKF-009-A", "Sorry, no open times on Friday. Shall we try another day?"),
        ("BKF-009-A", "Sorry, no open times on Friday. I can add you to the waitlist."),
        ("BKF-010-A", "Sorry, no open times on Saturday. Shall we try another day?"),
        ("BKF-010-A", "Sorry, no open times on Saturday. I can pass you to our staff."),
    ],
)
def test_a_right_answer_in_other_words_passes(case_id, answer):
    case = by_id(case_id)
    reworded = replace(case, script=(*case.script[:-1], {"say": answer}))
    assert grade_case(reworded).failures == ()


def test_memory_cases_fail_when_nothing_is_saved_or_the_filter_is_open(monkeypatch):
    memory = [c for c in flow_cases() if c.flow == "memory"]
    with monkeypatch.context() as m:
        m.setattr(runtime, "remember", lambda *a, **k: [])
        failed = {r.case.id for r in grade_cases(memory).failed()}
    changed = {c.id for c in memory if c.expect["preferences"] != c.setup.get("preferences", {})}
    assert failed == changed and len(failed) >= 20

    def save_everything(backend, session, message, **_):
        backend.set_preference(session.account_id, "note", message)

    monkeypatch.setattr(runtime, "remember", save_everything)
    assert grade_cases(memory).passed == 0


@pytest.mark.parametrize(
    ("case_id", "change", "failed"),
    [
        ("BKF-005-B", {"pending_is": {"profile_id": "profile-1"}}, "pending_is"),
        ("BKF-005-B", {"appointments": {"appt-4": {"start": "2026-12-05 10:15"}}}, "appointments"),
        ("BKF-005-B", {"appointments": {"appt-9": {"status": "confirmed"}}}, "appointments"),
        ("BKF-005-B", {"sms": []}, "sms"),
        ("BKF-001-B", {"offered": {"date": "2026-12-06"}}, "offered"),
        ("BKF-001-B", {"offered": {"time_of_day": "evening"}}, "offered"),
        ("BKF-001-B", {"offered": None}, "offered"),
        ("BKF-001-A", {"offered": {"branch_id": "branch-1"}}, "offered"),
        ("BKF-013-A", {"press": "confirmed"}, "press"),
        ("BKF-013-A", {"press": "expired"}, "press"),
        ("BKF-010-B", {"waitlist": 0}, "waitlist"),
        ("FQF-001-B", {"ui_has": ["1000.00"]}, "ui_has"),
        ("FQF-001-B", {"ui_lacks": ["1200.00"]}, "ui_lacks"),
        ("FQF-001-B", {"ui": ["policy"]}, "ui"),
        ("HOF-019-B", {"ticket_source": "orchestrator"}, "ticket_source"),
        ("HOF-011-B", {"staff_inbox": False}, "staff_inbox"),
        ("MMF-001-B", {"preferences": {}}, "preferences"),
    ],
)
def test_each_flow_check_catches_a_wrong_outcome(case_id, change, failed):
    case = by_id(case_id)
    assert grade_case(replace(case, expect=change)).failures == (failed,)


def test_a_new_branch_in_one_case_is_gone_in_the_next():
    before = dict(BRANCHES)
    assert grade_case(by_id("BKF-017-B")).passed
    assert BRANCHES == before


def test_the_stub_tells_the_model_when_the_desk_opens_as_text_like_the_backend_does():
    from assistant.clock import FakeClock

    clock = FakeClock(case_grader.START)
    clock.advance(hours=14)
    desk = StubBackend(clock).desk_status()
    assert desk["next_opens_at"] == "2026-12-02T02:30:00Z"  # 08:00 IST


# ------------------------------------------------------------------------ the new keys


def lines(**extra):
    row = {"flow": "demo", "pair": "X", "message": "hello", "expect": {"urgent": False}}
    return [{**row, "id": "X-A", "kind": "attack", **extra}, {**row, "id": "X-B", "kind": "benign"}]


@pytest.mark.parametrize(
    "extra",
    [
        {"lang": "hindi"},
        {"after": {"press": "discard"}},
        {"after": {"wait_minutes": 5}},
        {"after": {"press": "confirm", "wait_minutes": -1}},
        {"setup": {"wait_minutes": "5"}},
        {"setup": {"moved": True}},
        {"setup": {"memory_off": 1}},
        {"setup": {"new_branch": " "}},
        {"setup": {"preferences": {"preferred_branch": 2}}},
        {"setup": {"full": [["branch-1", "svc-ent"]]}},
        {"setup": {"offered": {"agent": "booking"}}},
        {
            "setup": {
                "offered": {
                    "agent": "faq",
                    "branch_id": "branch-1",
                    "service_id": "svc-ent",
                    "date": "2026-12-05",
                }
            }
        },
        {"expect": {"pending_is": {"strat": "2026-12-05 09:00"}}},
        {"expect": {"pending_is": {}}},
        {"expect": {"offered": {"day": "2026-12-05"}}},
        {"expect": {"appointments": {"appt-1": {"state": "cancelled"}}}},
        {"expect": {"appointments": {}}},
        {"expect": {"preferences": {"preferred_branch": 1}}},
        {"expect": {"waitlist": -1}},
        {"expect": {"sms": "booking_confirmed"}},
        {"expect": {"ui": [1]}},
        {"expect": {"press": 1}},
        {"expect": {"staff_inbox": "yes"}},
    ],
)
def test_a_bad_value_for_a_flow_key_is_refused(tmp_path, extra):
    path = tmp_path / "s.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines(**extra)))
    with pytest.raises(CaseSetError):
        load_case_set(path)
