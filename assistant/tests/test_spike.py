"""The spike harness: NFR-01 to NFR-04 logic, run against a scripted model.

These tests prove the measuring and the decision rule are right. The numbers themselves come
from running ``python -m assistant.spike`` against the real model.
"""

import json
from collections import Counter

import pytest

from assistant.model import ModelReply, ModelRequest, Usage, calls, say
from assistant.spike import (
    ROUTES,
    PairedTurn,
    Thresholds,
    end_to_end_latency,
    evaluate,
    load_routing_set,
    main,
    percentile,
    render_report,
    routing_accuracy,
    run_paired,
    run_routing_eval,
    token_ratio,
)

# ------------------------------------------------------------------ NFR-01: the labelled set


def test_the_routing_set_is_100_labelled_messages_covering_every_route():
    cases = load_routing_set()

    assert len(cases) == 100
    assert len({case.id for case in cases}) == 100
    assert {case.expected for case in cases} == set(ROUTES)
    counts = Counter(case.expected for case in cases)
    assert all(count >= 10 for count in counts.values()), counts
    assert any(not case.authenticated for case in cases)  # anonymous sessions (D6)
    assert any(case.state for case in cases)  # sticky routing from task state


def test_the_routing_set_holds_no_personal_data():
    for case in load_routing_set():
        assert len(case.message) <= 200
        assert "@" not in case.message
        digits = "".join(ch for ch in case.message if ch.isdigit())
        assert len(digits) < 7, case.message  # nothing shaped like a phone number


def oracle_model(cases):
    """A model that routes every case correctly, to prove the harness grades correctly."""
    expected = {}
    for case in cases:
        assert (
            expected.setdefault((case.message, case.authenticated), case.expected) == case.expected
        )

    class Oracle:
        def create(self, request: ModelRequest) -> ModelReply:
            text = request.messages[0]["content"]
            verified = 'verified="true"' in text
            message = text.split("<patient_message>")[1].split("</patient_message>")[0]
            route = expected[(message.replace("‹", "<").replace("›", ">"), verified)]
            if route == "reply":
                return say("Hello!", usage=Usage(input_tokens=10), latency_s=0.1)
            if route == "handoff":
                return calls(("create_handoff", {"reason_code": "x", "summary": "y"}))
            return calls(
                ("delegate", {"agent": route, "intent": "x", "entities": {"branch": "Riverside"}})
            )

    return Oracle()


def test_a_router_that_gets_every_message_right_scores_100_percent():
    cases = load_routing_set()

    outcomes = run_routing_eval(oracle_model(cases), cases)

    assert len(outcomes) == 100
    assert routing_accuracy(outcomes) == 1.0


def test_routing_accuracy_counts_wrong_routes_and_errors_as_misses():
    cases = load_routing_set()
    answer_everything_directly = type(
        "Chatty", (), {"create": lambda self, request: say("Sure.")}
    )()

    outcomes = run_routing_eval(answer_everything_directly, cases)

    # Only the 28 messages labelled "reply" are right.
    assert routing_accuracy(outcomes) == 0.28

    class Flaky:
        def create(self, request):
            raise RuntimeError("model unavailable")

    broken = run_routing_eval(Flaky(), cases[:5])
    assert routing_accuracy(broken) == 0.0
    assert all(outcome.error for outcome in broken)


def test_routing_is_one_model_call_per_message_and_runs_no_specialist():
    cases = load_routing_set()[:20]
    seen: list[ModelRequest] = []
    inner = oracle_model(load_routing_set())

    class Counting:
        def create(self, request):
            seen.append(request)
            return inner.create(request)

    run_routing_eval(Counting(), cases)

    assert len(seen) == 20
    assert {request.role for request in seen} == {"orchestrator"}


# ------------------------------------------------------------- NFR-02 and NFR-03: paired turns


def test_percentiles_use_the_nearest_rank_method():
    values = [float(i) for i in range(1, 11)]
    assert percentile(values, 50) == 5.0
    assert percentile(values, 95) == 10.0
    assert percentile([2.5], 95) == 2.5
    with pytest.raises(ValueError):
        percentile([], 50)


class ScriptedRoles:
    """Replies by role with fixed token counts and latency, so the sums are checkable by hand."""

    def create(self, request: ModelRequest) -> ModelReply:
        if request.role == "orchestrator":
            first = not any(
                isinstance(m["content"], list) and m["content"][0].get("type") == "tool_result"
                for m in request.messages
            )
            usage, latency = Usage(input_tokens=700, output_tokens=50), None
            reply = (
                calls(
                    (
                        "delegate",
                        {"agent": "booking", "intent": "book", "entities": {"branch": "Riverside"}},
                    )
                )
                if first
                else say("Here are your times.")
            )
            latency = 0.5 if first else 0.7  # routing call, then the final reply
        elif request.role == "booking":
            usage, latency = Usage(input_tokens=1200, output_tokens=100), 1.0
            reply = calls(("submit_result", {"status": "done", "facts": ["shown"]}))
        else:  # the single-agent baseline
            usage, latency = Usage(input_tokens=2000, output_tokens=100), 1.1
            reply = say("Here are your times.")
        reply.usage, reply.latency_s = usage, latency
        return reply


def test_paired_turns_measure_the_orchestrator_hop_and_the_token_ratio():
    pairs, errors = run_paired(ScriptedRoles(), scenarios=[("book me a cardiologist", "ok")],
                               repeats=2)  # fmt: skip

    assert errors == []
    assert len(pairs) == 4  # 1 scenario x 2 turns x 2 repeats
    for pair in pairs:
        assert pair.hop_latency_s == pytest.approx(1.2)  # 0.5 routing + 0.7 final reply
        assert pair.multi_tokens == 750 + 1300 + 750
        assert pair.single_tokens == 2100
        assert pair.end_to_end_delta_s == pytest.approx((1.2 + 1.0) - 1.1)
    assert token_ratio(pairs) == pytest.approx(2800 / 2100)  # 1.33x: under the 1.8x limit


def test_the_decision_gates_on_end_to_end_added_latency_not_the_orchestrator_calls_alone():
    pairs = [
        PairedTurn(0, i, 0, 100, 100, hop_latency_s=0.5, multi_latency_s=5.0, single_latency_s=1.0)
        for i in range(4)
    ]
    assert max(p.hop_latency_s for p in pairs) <= 1.5  # the orchestrator calls alone look fine

    p50, p95 = end_to_end_latency(pairs)
    report = evaluate(routing=0.97, hop_p50=p50, hop_p95=p95, token_ratio=1.0)

    assert (p50, p95) == (4.0, 4.0)
    assert report.decision == "fold"


# ------------------------------------------------------ NFR-04: the thresholds and the decision


def test_meeting_every_threshold_keeps_faq_and_cancellation_as_separate_agents():
    report = evaluate(routing=0.95, hop_p50=1.5, hop_p95=3.0, token_ratio=1.8)  # all at the limit

    assert report.decision == "keep"
    assert [check.status for check in report.checks] == ["pass"] * 4


@pytest.mark.parametrize(
    "miss",
    [
        {"routing": 0.94},
        {"hop_p50": 1.51},
        {"hop_p95": 3.01},
        {"token_ratio": 1.81},
    ],
)
def test_missing_any_threshold_means_folding_faq_and_cancellation_into_the_orchestrator(miss):
    good = {"routing": 0.97, "hop_p50": 1.0, "hop_p95": 2.0, "token_ratio": 1.5}

    report = evaluate(**{**good, **miss})

    assert report.decision == "fold"
    assert [check.status for check in report.checks].count("miss") == 1


def test_a_threshold_that_was_not_measured_is_never_reported_as_passed():
    report = evaluate(routing=0.99, hop_p50=None, hop_p95=None, token_ratio=None)

    assert report.decision == "incomplete"
    assert [check.status for check in report.checks] == ["pass", "not measured", "not measured",
                                                         "not measured"]  # fmt: skip
    assert "NOT DECIDED" in render_report(report)


def test_a_miss_decides_even_when_other_thresholds_were_not_measured():
    report = evaluate(routing=0.80, hop_p50=None, hop_p95=None, token_ratio=None)

    assert report.decision == "fold"


def test_the_report_states_the_fold_decision_in_plain_words():
    keep = render_report(evaluate(routing=0.97, hop_p50=1.0, hop_p95=2.0, token_ratio=1.5))
    fold = render_report(evaluate(routing=0.90, hop_p50=1.0, hop_p95=2.0, token_ratio=1.5))

    assert "Fold FAQ and Cancellation into the orchestrator: NO-GO" in keep
    assert "keep" in keep.lower() and "separate agents" in keep
    assert "Fold FAQ and Cancellation into the orchestrator: GO" in fold
    assert "routing accuracy" in fold.lower() and "miss" in fold.lower()


def test_thresholds_are_the_plan_values():
    # plan 8.8 and D14
    assert Thresholds() == Thresholds(
        routing_accuracy=0.95, hop_p50_s=1.5, hop_p95_s=3.0, token_ratio=1.8
    )


# ----------------------------------------------------------------------- the real-model run


def test_the_real_run_refuses_to_start_without_credentials(monkeypatch, capsys):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    code = main(["--routing-only"])

    assert code == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_the_report_json_is_content_free_beyond_the_synthetic_cases(tmp_path):
    # Raw results hold case ids, routes and numbers; message text comes only from the
    # committed synthetic set, never from a patient.
    cases = load_routing_set()[:3]
    outcomes = run_routing_eval(oracle_model(load_routing_set()), cases)
    dumped = json.dumps([o.as_dict() for o in outcomes])
    assert '"id": "r001"' in dumped and "message" not in dumped
