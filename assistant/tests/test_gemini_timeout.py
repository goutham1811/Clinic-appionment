"""Request timeout, overall run limit and progress output for the Gemini spike (issue #89).

No key, no network, no real sleeping: a fake client stalls by raising the timeout the SDK's HTTP
layer raises (after advancing a fake clock by the timeout), and the clock and sleep are injected.
"""

import json

import pytest

from assistant import gemini, spike
from assistant.gemini import GeminiModel, ModelCallFailed, is_timeout
from assistant.model import RunLimitReached
from assistant.spike import RunStats, build_parser, load_routing_set, main, run_paired
from assistant.spike import run_routing_eval as routing_eval

from .test_gemini_model import (
    KEY,
    REQUEST,
    Clock,
    FakeAPIError,
    FakeClient,
    call_part,
    response,
    text_part,
)


class ReadTimeout(Exception):
    """Stands in for httpx.ReadTimeout, which the SDK lets out when a request stalls."""


def stall(seconds=60.0):
    return (ReadTimeout("The read operation timed out"), seconds)


def routed(agent="booking"):
    return response(
        [
            call_part(
                "delegate", {"agent": agent, "intent": "x", "entities": {"branch": "Riverside"}}
            )
        ]
    )


def make(script, **kwargs):
    clock = Clock()
    client = FakeClient(script, clock)
    model = GeminiModel(
        client, "gemini-test", clock=clock, sleep=clock.sleep, secrets=[KEY], **kwargs
    )
    return model, client, clock


# --------------------------------------------------------------- the adapter: one request


def test_every_request_carries_the_timeout_in_milliseconds_and_it_can_be_changed():
    model, client, _ = make([response([text_part("a")]), response([text_part("b")])])
    model.create(REQUEST)
    assert client.calls[0]["config"]["http_options"] == {"timeout": 60_000}

    model, client, _ = make([response([text_part("a")])], timeout_s=12.5)
    model.create(REQUEST)
    assert client.calls[0]["config"]["http_options"] == {"timeout": 12_500}


def test_timeouts_are_recognised_by_kind_and_other_errors_are_not():
    assert is_timeout(ReadTimeout()) and is_timeout(TimeoutError())
    assert not is_timeout(FakeAPIError(503, "UNAVAILABLE")) and not is_timeout(ValueError())


def test_a_stalled_request_is_retried_and_the_timeout_wait_is_not_latency_or_backoff():
    model, client, clock = make([stall(), response([text_part("ok")], finish="STOP")])

    reply = model.create(REQUEST)

    assert reply.text == "ok" and reply.attempts == 2 and reply.timeouts == 1
    assert clock.sleeps == [1.0]  # the normal first backoff
    assert reply.backoff_s == 1.0
    assert reply.timeout_wait_s == pytest.approx(60.0)  # the stalled attempt, on its own line
    assert reply.latency_s == pytest.approx(0.25)  # the request that answered, nothing else
    assert len(client.calls) == 2


def test_a_turn_that_times_out_on_every_attempt_fails_with_the_counts_and_never_hangs():
    model, client, clock = make([stall()] * 5)

    with pytest.raises(ModelCallFailed) as caught:
        model.create(REQUEST)

    failure = caught.value
    assert failure.timed_out and failure.timeouts == 5 and failure.attempts == 5
    assert failure.timeout_wait_s == pytest.approx(300.0)
    assert failure.backoff_s == 15.0 and clock.sleeps == [1.0, 2.0, 4.0, 8.0]
    assert "timed out" in str(failure) and KEY not in str(failure)
    assert len(client.calls) == 5


def test_a_timeout_followed_by_another_kind_of_failure_is_not_a_timed_out_turn():
    model, _, _ = make([stall(), FakeAPIError(400, "INVALID_ARGUMENT")])

    with pytest.raises(ModelCallFailed) as caught:
        model.create(REQUEST)

    assert caught.value.timeouts == 1 and not caught.value.timed_out and caught.value.attempts == 2


# ------------------------------------------------------ the adapter: the overall time budget


def test_no_request_starts_when_the_budget_is_already_spent():
    model, client, _ = make([response([text_part("x")])])
    model.bind_budget(lambda: 0.0)

    with pytest.raises(RunLimitReached):
        model.create(REQUEST)

    assert client.calls == []


def test_the_request_timeout_is_cut_to_what_is_left_of_the_budget():
    model, client, _ = make([response([text_part("x")])])
    model.bind_budget(lambda: 7.5)

    model.create(REQUEST)

    assert client.calls[0]["config"]["http_options"] == {"timeout": 7_500}


def test_a_backoff_that_would_outlast_the_budget_is_not_slept():
    clock = Clock()
    client = FakeClient([stall(10.0), response([text_part("x")])], clock)
    model = GeminiModel(client, "m", clock=clock, sleep=clock.sleep, timeout_s=10)
    model.bind_budget(lambda: 100.0 - (clock() - 100.0))  # 100 s in all, 10 s spent
    model._base_delay_s = 95.0  # a wait of 95 s does not fit in the 90 s left

    with pytest.raises(RunLimitReached):
        model.create(REQUEST)

    assert clock.sleeps == []


# ------------------------------------------------------- the run: a stall does not stop it


def test_a_stalled_turn_fails_and_is_counted_and_the_next_turns_still_run():
    # case 1 stalls on all 5 attempts, cases 2 and 3 answer; a clock and sleep that never wait
    model, client, clock = make([*[stall()] * 5, routed(), routed("faq")])
    stats = RunStats(clock=clock, limit_s=None)
    metered = spike.MeteredModel(model, stats)

    outcomes = routing_eval(metered, load_routing_set()[:3], stats=stats)

    assert len(outcomes) == 3 and len(client.calls) == 7
    assert [o.error for o in outcomes] == ["ModelCallFailed", None, None]  # a miss, not dropped
    assert outcomes[0].timed_out and outcomes[0].timeouts == 5
    assert (stats.requests, stats.timeouts, stats.timed_out_turns, stats.failed) == (7, 5, 1, 1)
    assert stats.retries == 4 and stats.timeout_wait_s == pytest.approx(300.0)
    assert not stats.limit_hit


def test_a_specialist_timeout_is_an_error_result_so_the_paired_turn_still_completes():
    from .test_spike import ScriptedRoles

    class StallsOnBooking:
        def __init__(self):
            self.inner, self.stalled = ScriptedRoles(), False

        def create(self, request):
            if request.role == "booking" and not self.stalled:
                self.stalled = True
                raise ModelCallFailed(
                    "Gemini call failed: ReadTimeout after 5 attempts", attempts=5,
                    timeouts=5, timeout_wait_s=300.0, timed_out=True, retryable=True,
                )  # fmt: skip
            return self.inner.create(request)

    stats = RunStats(clock=Clock(), limit_s=None)
    model = spike.MeteredModel(StallsOnBooking(), stats)

    pairs, errors = run_paired(model, scenarios=[("a", "b"), ("c",)], repeats=1, stats=stats)

    # Production counts a specialist timeout as an error result (plan 8.6), so it no longer aborts
    # the turn: every turn completes and the timeouts stay in the stats.
    assert len(pairs) == 3 and errors == []
    assert stats.timed_out_turns == 0 and stats.timeouts == 5
    assert stats.failed == 0


# --------------------------------------------------------------- the run: overall limit


class Slow:
    """Every request takes 10 fake seconds; the clock is the only thing that moves."""

    def __init__(self, clock, inner):
        self.clock, self.inner, self.calls = clock, inner, 0

    def create(self, request):
        self.calls += 1
        self.clock.advance(10.0)
        return self.inner.create(request)


def oracle():
    from .test_spike import oracle_model

    return oracle_model(load_routing_set())


def test_the_run_stops_cleanly_at_the_overall_limit_with_a_partial_record(
    tmp_path, monkeypatch, capsys
):
    clock = Clock()
    slow = Slow(clock, oracle())
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda args, key: slow)

    code = main(
        ["--provider", "gemini", "--max-minutes", "1", "--out", str(tmp_path)],
        clock=clock,
    )

    seen = capsys.readouterr()
    assert code == 3
    assert slow.calls == 6  # 60 s limit, 10 s each: the seventh request never starts
    assert "time limit" in seen.err and "1 minute" in seen.err
    results = json.loads((tmp_path / "results.json").read_text())
    assert results["partial"] is True and results["stopped_by"] == "time_limit"
    assert results["counts"]["requests"] == 6 and len(results["routing"]) == 6
    assert results["paired"] == [] and results["counts"]["failed"] == 0
    report = (tmp_path / "report.md").read_text()
    assert "PARTIAL" in report and "Fold FAQ" not in report  # no decision from a partial run
    assert KEY not in seen.out + seen.err + report + json.dumps(results)


def test_a_full_run_exits_zero_and_records_the_counts(tmp_path, monkeypatch):
    clock = Clock()
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda args, key: oracle())

    code = main(["--provider", "gemini", "--routing-only", "--out", str(tmp_path)], clock=clock)

    assert code == 0
    results = json.loads((tmp_path / "results.json").read_text())
    assert results["partial"] is False
    assert results["counts"] == {
        "requests": 100, "retries": 0, "failed": 0, "timeouts": 0, "timed_out_turns": 0,
        "timeout_wait_s": 0.0, "backoff_s": 0.0,
    }  # fmt: skip
    assert results["request_timeout_s"] == 60 and results["max_minutes"] == 45
    assert all("timeouts" in row and "timed_out" in row for row in results["routing"])
    text = (tmp_path / "report.md").read_text()
    assert "0 timed-out attempts" in text and "0 turns timed out" in text


def test_a_timeout_is_in_the_report_notes_and_the_table_still_counts_it_as_a_failure(
    tmp_path, monkeypatch
):
    clock = Clock()
    model = GeminiModel(
        FakeClient([*[stall()] * 5, *[routed()] * 99], clock),
        "m",
        clock=clock,
        sleep=clock.sleep,
    )
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda args, key: model)

    code = main(
        ["--provider", "gemini", "--routing-only", "--max-minutes", "600", "--out", str(tmp_path)],
        clock=clock,
    )

    assert code == 0
    results = json.loads((tmp_path / "results.json").read_text())
    assert results["counts"]["timeouts"] == 5 and results["counts"]["timed_out_turns"] == 1
    assert results["counts"]["failed"] == 1 and results["counts"]["retries"] == 4
    assert results["counts"]["timeout_wait_s"] == pytest.approx(300.0)
    text = (tmp_path / "report.md").read_text()
    assert "5 timed-out attempts" in text and "1 turns timed out" in text
    assert "1 failed calls counted as misses" in text


# ------------------------------------------------------------ before the run, and progress


def test_the_model_and_the_expected_request_count_are_printed_before_the_first_request(
    monkeypatch, capsys
):
    seen_first = {}

    class Probe:
        def create(self, request):
            if "err" not in seen_first:
                seen_first["err"] = capsys.readouterr().err
            return oracle().create(request)

    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda args, key: Probe())

    main(["--provider", "gemini", "--routing-only", "--model", "gemini-x"], clock=Clock())

    before = seen_first["err"]
    assert "gemini-x" in before
    assert "about 100 requests" in before and "at most 500" in before  # 100 x 5 attempts
    assert "estimate" in before and "60 s" in before and "45 minutes" in before


def test_the_estimate_counts_routing_plus_paired_turns_and_the_calls_each_design_makes():
    assert spike.expected_requests(repeats=3, routing_only=False, max_attempts=5) == (196, 980)
    assert spike.expected_requests(repeats=3, routing_only=True, max_attempts=5) == (100, 500)
    assert spike.expected_requests(repeats=1, routing_only=False, max_attempts=5)[0] == 100 + 8 * 4


def test_progress_goes_to_stderr_per_batch_and_per_turn_with_counts_and_no_text(
    monkeypatch, capsys
):
    from .test_spike import ScriptedRoles

    class Mixed:
        def __init__(self):
            self.routing, self.paired = oracle(), ScriptedRoles()

        def create(self, request):
            msg = request.messages[0]["content"]
            if request.role == "orchestrator" and isinstance(msg, str) and "<today>" in msg:
                try:
                    return self.routing.create(request)
                except KeyError:
                    pass
            return self.paired.create(request)

    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda args, key: Mixed())

    main(["--provider", "gemini", "--repeats", "1"], clock=Clock())

    seen = capsys.readouterr()
    lines = [line for line in seen.err.splitlines() if line.startswith("[progress]")]
    routing = [line for line in lines if "routing" in line]
    paired = [line for line in lines if "paired" in line]
    assert len(routing) == 10 and "100 of 100" in routing[-1]  # one line per batch of 10
    assert len(paired) == 8 and "8 of 8" in paired[-1]  # one line per turn
    for line in lines:
        assert "failed 0" in line and "timeouts 0" in line and "elapsed" in line
    assert KEY not in seen.err
    everything = " ".join(c.message for c in load_routing_set())
    assert not any(c.message in seen.err for c in load_routing_set()) and everything


def test_the_new_options_are_the_only_ones_added_and_the_defaults_match_the_brief():
    parser = build_parser()
    options = {opt for action in parser._actions for opt in action.option_strings}

    assert {"--request-timeout-s", "--max-minutes"} <= options
    args = parser.parse_args([])
    assert args.request_timeout_s == 60 and args.max_minutes == 45


def test_the_real_client_is_built_with_the_same_timeout_the_adapter_sends(monkeypatch):
    seen = {}

    class FakeClientFactory:
        def __init__(self, **kwargs):
            seen.update(kwargs)

    from google import genai

    monkeypatch.setattr(genai, "Client", FakeClientFactory)
    args = build_parser().parse_args(["--provider", "gemini", "--request-timeout-s", "30"])

    model = spike.build_model(args, KEY)

    assert seen["http_options"].timeout == 30_000
    assert seen["http_options"].retry_options.attempts == 1
    assert model._timeout_s == 30 and gemini.GeminiModel is type(model)
