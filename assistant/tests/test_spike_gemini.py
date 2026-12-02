"""The spike on the Gemini provider: provisional labelling, failures counted, synthetic only.

No key and no network: the model is scripted, and the key check is driven through the
environment and a temporary key file.
"""

import json
import math

import pytest

from assistant import gemini, spike
from assistant.gemini import ModelCallFailed
from assistant.model import ModelReply, ModelRequest, Usage, calls, say
from assistant.spike import (
    PairedTurn,
    build_parser,
    end_to_end_latency,
    evaluate,
    load_routing_set,
    main,
    render_report,
    run_paired,
    run_routing_eval,
)

KEY = "AIzaSy-fake-key-for-tests-0123456789"


@pytest.fixture(autouse=True)
def no_real_key_file(tmp_path, monkeypatch):
    monkeypatch.setattr(gemini, "GEMINI_KEY_FILE", tmp_path / "no-such-key-file")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ASSISTANT_MODEL", raising=False)


# ----------------------------------------------------------------- the provider switch


def test_the_gemini_run_refuses_clearly_without_a_key(capsys):
    code = main(["--provider", "gemini", "--routing-only"])

    err = capsys.readouterr().err
    assert code == 2
    assert "GEMINI_API_KEY" in err and "no-such-key-file" in err
    assert "ANTHROPIC" not in err


@pytest.mark.parametrize("mode, content", [(0o600, ""), (0o664, ""), (0o600, "\n "), (0o664, "x")])
def test_no_live_call_can_start_without_a_non_empty_key_in_a_private_file(
    tmp_path, monkeypatch, capsys, mode, content
):
    key_file = tmp_path / "key"
    key_file.write_text(content)
    key_file.chmod(mode)
    monkeypatch.setattr(gemini, "GEMINI_KEY_FILE", key_file)

    def must_not_be_built(args, key):
        raise AssertionError("a model was built, so a live call could have started")

    monkeypatch.setattr(spike, "build_model", must_not_be_built)

    code = main(["--provider", "gemini"])

    err = capsys.readouterr().err
    assert code == 2
    assert "GEMINI_API_KEY" in err or "chmod 600" in err


def test_building_the_gemini_model_with_no_key_fails_before_the_sdk_is_touched(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def no_sdk(name, *args, **kwargs):
        if name.startswith("google"):
            raise AssertionError("the SDK was imported with no key")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_sdk)
    args = build_parser().parse_args(["--provider", "gemini"])

    for key in (None, "", "   "):
        with pytest.raises(gemini.GeminiKeyMissing):
            spike.build_model(args, key)


def test_the_anthropic_run_is_still_the_default_and_still_asks_for_its_own_key(capsys):
    code = main(["--routing-only"])

    assert code == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().err


def test_the_model_name_defaults_per_provider_and_comes_from_assistant_model(monkeypatch):
    parser = build_parser()
    args = parser.parse_args(["--provider", "gemini"])
    assert spike.model_name(args) == gemini.DEFAULT_GEMINI_MODEL
    assert spike.model_name(parser.parse_args([])) == spike.DEFAULT_MODEL
    assert spike.model_name(parser.parse_args(["--model", "x"])) == "x"
    monkeypatch.setenv("ASSISTANT_MODEL", "from-env")
    assert spike.model_name(parser.parse_args(["--provider", "gemini"])) == "from-env"


def test_there_is_no_option_to_feed_in_any_text_other_than_the_bundled_cases():
    options = {opt for action in build_parser()._actions for opt in action.option_strings}

    assert options == {
        "-h", "--help", "--provider", "--model", "--thinking",
        "--repeats", "--routing-only", "--out", "--request-timeout-s", "--max-minutes",
        "--check", "--daily-token-budget", "--daily-request-budget", "--state-dir",
            "--phase", "--measure", "--measure-file",
    }  # fmt: skip
    assert spike.ROUTING_SET.name == "spike-100.jsonl"
    assert spike.ROUTING_SET.is_relative_to(spike.Path(spike.__file__).resolve().parents[2])


# -------------------------------------------------------------- provisional result and re-run


def _patched_gemini_run(monkeypatch, model):
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda args, key: model)


def oracle():
    from .test_spike import oracle_model

    return oracle_model(load_routing_set())


def test_a_gemini_run_marks_the_report_and_the_decision_provisional(tmp_path, monkeypatch, capsys):
    _patched_gemini_run(monkeypatch, oracle())

    code = main(["--provider", "gemini", "--routing-only", "--out", str(tmp_path)])

    assert code == 0
    text = (tmp_path / "report.md").read_text()
    assert capsys.readouterr().out.strip() == text.strip()
    assert "PROVISIONAL" in text.splitlines()[0]
    assert "Gemini free tier, not the production model" in text
    decision = next(line for line in text.splitlines() if line.startswith("Fold FAQ"))
    assert "PROVISIONAL" in decision
    assert "python -m assistant.spike --provider anthropic --model claude-sonnet-5-5" in text
    results = json.loads((tmp_path / "results.json").read_text())
    assert results["provisional"] is True and results["provider"] == "gemini"
    assert results["model"] == gemini.DEFAULT_GEMINI_MODEL


def test_an_anthropic_run_is_not_labelled_provisional(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    monkeypatch.setattr(spike, "build_model", lambda args, key: oracle())

    main(["--routing-only", "--out", str(tmp_path)])

    assert "PROVISIONAL" not in (tmp_path / "report.md").read_text()
    assert json.loads((tmp_path / "results.json").read_text())["provisional"] is False


def test_the_provisional_label_applies_to_every_decision_wording():
    for report in (
        evaluate(routing=0.97, hop_p50=1.0, hop_p95=2.0, token_ratio=1.5),  # keep
        evaluate(routing=0.90, hop_p50=1.0, hop_p95=2.0, token_ratio=1.5),  # fold
        evaluate(routing=0.99, hop_p50=None, hop_p95=None, token_ratio=None),  # not decided
    ):
        text = render_report(report, provisional="Gemini free tier, not the production model")
        decision = next(line for line in text.splitlines() if line.startswith("Fold FAQ"))
        assert "PROVISIONAL" in decision


def test_the_key_never_reaches_the_output_files_or_the_terminal(tmp_path, monkeypatch, capsys):
    _patched_gemini_run(monkeypatch, oracle())

    main(["--provider", "gemini", "--routing-only", "--out", str(tmp_path)])

    seen = capsys.readouterr()
    everything = seen.out + seen.err + "".join(p.read_text() for p in tmp_path.iterdir())
    assert KEY not in everything


# ---------------------------------------------------- a turn that still fails is a failure


class FailsOn:
    """Scripted roles, but one chosen booking call fails for good, as after exhausted retries."""

    def __init__(self, fail_booking_call: int):
        from .test_spike import ScriptedRoles

        self.inner = ScriptedRoles()
        self.fail_at = fail_booking_call
        self.booking_calls = 0

    def create(self, request: ModelRequest) -> ModelReply:
        if request.role == "booking":
            self.booking_calls += 1
            if self.booking_calls == self.fail_at:
                raise ModelCallFailed(
                    "Gemini call failed: HTTP 429 after 5 attempts", status=429, attempts=5,
                    backoff_s=31.0, retryable=True,
                )  # fmt: skip
        return self.inner.create(request)


def test_a_failed_turn_and_the_turns_after_it_are_all_counted_as_failures():
    pairs, errors = run_paired(FailsOn(2), scenarios=[("one", "two", "three")], repeats=1)

    assert len(pairs) == 1  # turn 0 completed
    assert len(errors) == 2  # turn 1 failed and turn 2 could not run: neither is dropped
    assert "turn 1" in errors[0] and "ModelCallFailed" in errors[0]
    assert "turn 2" in errors[1] and "not run" in errors[1]
    assert "Gemini call failed" not in " ".join(errors)  # the type name only, never any text


def test_failed_turns_count_against_the_latency_threshold_instead_of_vanishing():
    pairs, errors = run_paired(FailsOn(2), scenarios=[("one", "two", "three")], repeats=1)
    honest = end_to_end_latency(pairs)  # what dropping the failures would have reported
    counted = end_to_end_latency(pairs, failed_turns=len(errors))

    assert honest[1] < 3.0  # looked fine
    assert math.isinf(counted[0]) and math.isinf(counted[1])  # 2 of 3 turns failed
    report = evaluate(routing=0.97, hop_p50=counted[0], hop_p95=counted[1], token_ratio=1.0)
    assert report.decision == "fold"
    assert "failed turns" in render_report(report)


def test_one_failure_among_many_turns_moves_only_the_percentile_it_reaches():
    pairs = [PairedTurn(0, i, 0, 100, 100, 0.5, 2.0, 1.0) for i in range(24)]  # delta 1.0 each

    assert end_to_end_latency(pairs, failed_turns=0) == (1.0, 1.0)
    p50, p95 = end_to_end_latency(pairs, failed_turns=1)  # 1 of 25
    assert (p50, p95) == (1.0, 1.0)  # nearest rank 24 of 25 for p95
    p50, p95 = end_to_end_latency(pairs, failed_turns=2)  # 2 of 26
    assert p50 == 1.0 and math.isinf(p95)


def test_a_routing_call_that_fails_after_retries_is_a_miss_that_keeps_its_waiting_time():
    class Down:
        def create(self, request):
            raise ModelCallFailed("x", status=503, attempts=5, backoff_s=31.0, retryable=True)

    outcomes = run_routing_eval(Down(), load_routing_set()[:3])

    assert all(not o.correct and o.error == "ModelCallFailed" for o in outcomes)
    assert [o.backoff_s for o in outcomes] == [31.0] * 3
    assert outcomes[0].as_dict()["backoff_s"] == 31.0


# --------------------------------------------------------- waiting is not latency


def test_waiting_to_retry_is_recorded_per_turn_and_kept_out_of_the_latency_figures():
    from .test_spike import ScriptedRoles

    class Waits:
        def create(self, request):
            reply = ScriptedRoles().create(request)
            reply.backoff_s = 2.0  # every call waited 2 s to retry
            return reply

    pairs, errors = run_paired(Waits(), scenarios=[("book me a cardiologist",)], repeats=1)

    assert errors == []
    [pair] = pairs
    # orchestrator 0.5 + 0.7, booking 1.0, baseline 1.1; the waits are not in any of them
    assert pair.multi_latency_s == pytest.approx(2.2)
    assert pair.single_latency_s == pytest.approx(1.1)
    assert pair.backoff_s == pytest.approx(2.0 * 4)  # 3 orchestrator-design calls, 1 baseline call
    assert pair.end_to_end_delta_s == pytest.approx(1.1)


def test_a_run_notes_the_total_waiting_and_that_it_is_excluded(tmp_path, monkeypatch):
    class WaitsOnRouting:
        def __init__(self):
            self.inner = oracle()

        def create(self, request):
            reply = self.inner.create(request)
            reply.backoff_s = 1.5
            return reply

    _patched_gemini_run(monkeypatch, WaitsOnRouting())

    main(["--provider", "gemini", "--routing-only", "--out", str(tmp_path)])

    text = (tmp_path / "report.md").read_text()
    assert "waiting to retry: 150.0 s in total" in text and "excluded from latency" in text
    results = json.loads((tmp_path / "results.json").read_text())
    assert results["backoff_s"] == pytest.approx(150.0)
    assert all(row["backoff_s"] == 1.5 for row in results["routing"])


def test_the_turn_result_adds_up_backoff_without_touching_latency():
    from assistant.runtime import CallRecord, TurnResult

    result = TurnResult("r", "reply", [], None, None, [], [
        CallRecord("orchestrator", 0.5, Usage(), backoff_s=1.0),
        CallRecord("booking", 0.25, Usage(), backoff_s=2.0),
    ], 0)  # fmt: skip

    assert result.backoff_s == 3.0 and result.model_latency_s == 0.75


def test_calls_and_say_still_build_replies_with_no_backoff():
    assert say("hi").backoff_s == 0.0 and calls(("x", {})).attempts == 1


def test_a_model_call_that_failed_for_good_is_not_swallowed_as_a_tool_error():
    from assistant.executor import RunSink, ToolExecutor

    from .helpers import make_world

    _, backend, session = make_world()
    executor = ToolExecutor(backend)

    def model_down(session, args, sink):
        raise ModelCallFailed("down", status=503, attempts=5)

    def bug(session, args, sink):
        raise ZeroDivisionError

    executor.register("delegate", model_down)
    with pytest.raises(ModelCallFailed):
        executor.call("orchestrator", session, "delegate", {}, RunSink())

    executor.register("delegate", bug)  # any other failure is still an error result, as before
    outcome = executor.call("orchestrator", session, "delegate", {}, RunSink())
    assert outcome == {"error": "tool_failed"}
