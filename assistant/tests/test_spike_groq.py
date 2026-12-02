"""The spike on the Groq provider (issue #91): plan, budgets, quota stop, resume, key hygiene.

No key and no network: the model is scripted, the key and state directory are temporary, and the
date is a fake ``utc_now``, so a multi-day run takes no real time.
"""

import json
from datetime import UTC, datetime

import pytest

from assistant import groq, groq_run, spike
from assistant.groq import QuotaStop
from assistant.model import ModelCallFailed, ModelReply, ModelRequest, Usage
from assistant.spike import PROVISIONAL_BASIS, load_routing_set, main

real_run_check = groq.run_check
KEY = "gsk_test_not_a_real_key_0123456789"
DAY1 = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
DAY2 = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(groq, "GROQ_KEY_FILE", tmp_path / "no-such-key-file")
    monkeypatch.setattr(groq_run, "DEFAULT_STATE_DIR", tmp_path / "default-state")
    for name in ("GROQ_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "ASSISTANT_MODEL"):
        monkeypatch.delenv(name, raising=False)


def oracle():
    from .test_spike import oracle_model

    return oracle_model(load_routing_set())


class Metered:
    """The oracle, with a token count on every reply and optional stops."""

    def __init__(self, tokens=100, quota_after=None):
        self.inner, self.tokens, self.quota_after, self.requests = oracle(), tokens, quota_after, 0

    def create(self, request: ModelRequest) -> ModelReply:
        if self.quota_after is not None and self.requests >= self.quota_after:
            raise QuotaStop("tokens per day (TPD) reached", reset_s=3600.0, attempts=1)
        self.requests += 1
        reply = self.inner.create(request)
        reply.usage = Usage(input_tokens=self.tokens, output_tokens=0)
        return reply


def run(monkeypatch, tmp_path, model, *extra, now=DAY1, code_only=True):
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda args, key: model)
    argv = [
        "--provider", "groq", "--routing-only",
        "--state-dir", str(tmp_path / "state"), "--out", str(tmp_path / "out"),
        *extra,
    ]  # fmt: skip
    return main(argv, utc_now=lambda: now)


def results(tmp_path):
    return json.loads((tmp_path / "out" / "results.json").read_text())


# ----------------------------------------------------------------------------- the plan


def test_the_plan_is_printed_before_the_run_with_model_requests_tokens_and_batches(
    tmp_path, monkeypatch, capsys
):
    code = run(monkeypatch, tmp_path, Metered(), "--daily-token-budget", "20000")

    out = capsys.readouterr().err
    assert code == 0
    assert out.startswith(f"Model: {groq.DEFAULT_GROQ_MODEL}.")
    assert "about 100 requests and about" in out and "tokens" in out
    assert "daily batch(es)" in out and "Batch 1:" in out and "Batch 2:" in out
    assert out.index("Batch 1:") < out.index("[progress]")


def test_the_provider_default_model_is_pinned_and_overridable(monkeypatch):
    class A:
        provider, model = "groq", None

    assert spike.model_name(A) == "openai/gpt-oss-120b"
    A.model = "other/model"
    assert spike.model_name(A) == "other/model"


def test_a_run_with_no_key_refuses_before_building_a_model(monkeypatch, capsys):
    monkeypatch.setattr(
        spike, "build_model", lambda a, k: (_ for _ in ()).throw(AssertionError("built"))
    )

    code = main(["--provider", "groq", "--routing-only"])

    assert code == 2 and "GROQ_API_KEY" in capsys.readouterr().err


def test_a_state_directory_inside_the_repository_is_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda a, k: Metered())
    inside = groq_run.REPO_ROOT / "assistant" / "state-should-not-exist"

    code = main(["--provider", "groq", "--routing-only", "--state-dir", str(inside)])

    assert code == 2 and "inside the repository" in capsys.readouterr().err
    assert not inside.exists()


# ------------------------------------------------------------------- a complete run


def test_a_whole_run_reports_provisional_and_merges_counts_with_the_key_nowhere(
    tmp_path, monkeypatch, capsys
):
    code = run(monkeypatch, tmp_path, Metered())

    seen = capsys.readouterr()
    text = (tmp_path / "out" / "report.md").read_text()
    assert code == 0
    assert "PROVISIONAL" in text.splitlines()[0] and groq.DEFAULT_GROQ_MODEL in text
    data = results(tmp_path)
    assert data["provisional"] is True and data["provider"] == "groq"
    assert data["counts"]["requests"] == 100 and data["counts"]["tokens"] == 10000
    assert list(data["days"]) == ["2026-12-02"]
    every_file = "".join(p.read_text() for p in (tmp_path / "state").iterdir())
    assert KEY not in seen.out + seen.err + text + every_file
    assert PROVISIONAL_BASIS  # the Gemini basis is unchanged


# ------------------------------------------------------- budgets, quota stop and resume


def test_a_request_budget_stops_cleanly_with_its_own_exit_code_and_a_clear_message(
    tmp_path, monkeypatch, capsys
):
    model = Metered()

    code = run(monkeypatch, tmp_path, model, "--daily-request-budget", "30")

    seen = capsys.readouterr()
    out = seen.out + seen.err
    assert code == groq_run.EXIT_QUOTA_STOP == 4
    assert model.requests == 30
    assert "Stopped cleanly" in out and "not a failure" in out
    assert "Remaining: 70 unit(s)" in out and "resets" in out
    assert "PARTIAL RUN" in (tmp_path / "out" / "report.md").read_text()
    assert results(tmp_path)["counts"]["failed"] == 0


def test_a_token_budget_stops_before_the_next_unit_would_pass_it(tmp_path, monkeypatch, capsys):
    model = Metered(tokens=100)

    code = run(monkeypatch, tmp_path, model, "--daily-token-budget", "5000")

    seen = capsys.readouterr()
    assert code == 4 and 0 < model.requests < 100
    assert "daily token budget" in seen.out + seen.err


def test_the_next_day_resumes_skips_finished_work_and_merges_both_days(
    tmp_path, monkeypatch, capsys
):
    first = Metered()
    assert run(monkeypatch, tmp_path, first, "--daily-request-budget", "40", now=DAY1) == 4
    capsys.readouterr()

    second = Metered()
    code = run(monkeypatch, tmp_path, second, "--daily-request-budget", "40", now=DAY2)

    out = capsys.readouterr().err
    assert code == 4 and first.requests == 40 and second.requests == 40
    assert "Resuming: 40 unit(s)" in out

    third = Metered()
    assert run(monkeypatch, tmp_path, third, "--daily-request-budget", "40", now=DAY2) == 4
    assert third.requests == 0 or third.requests < 40  # the day's budget is already partly used

    last = Metered()
    day3 = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
    assert run(monkeypatch, tmp_path, last, "--daily-request-budget", "40", now=day3) == 0
    data = results(tmp_path)
    assert data["counts"]["requests"] == 100 and len(data["routing"]) == 100
    assert sorted(data["days"]) == ["2026-12-02", "2026-12-03", "2026-12-04"]
    assert first.requests + second.requests + third.requests + last.requests == 100


def test_a_daily_quota_429_stops_cleanly_is_not_a_failure_and_is_not_retried(
    tmp_path, monkeypatch, capsys
):
    model = Metered(quota_after=10)

    code = run(monkeypatch, tmp_path, model)

    seen = capsys.readouterr()
    out = seen.out + seen.err
    assert code == 4 and model.requests == 10
    assert "Groq reported that a daily quota is used up" in out
    assert "in 3600 s" in out and "2026-12-02 10:00 UTC" in out
    data = results(tmp_path)
    assert data["counts"]["failed"] == 0 and data["counts"]["timed_out_turns"] == 0
    assert len(data["routing"]) == 10
    checkpoint = json.loads((tmp_path / "state" / groq_run.CHECKPOINT_NAME).read_text())
    assert len(checkpoint["routing"]) == 10


def test_a_run_for_a_different_model_does_not_reuse_the_checkpoint(tmp_path, monkeypatch, capsys):
    run(monkeypatch, tmp_path, Metered(), "--daily-request-budget", "5")
    capsys.readouterr()

    code = run(monkeypatch, tmp_path, Metered(), "--model", "other/model")

    assert code == 2 and "different run" in capsys.readouterr().err


# ---------------------------------------------------------------------- the checkpoint


def test_the_checkpoint_holds_ids_and_counts_only_and_is_written_atomically(tmp_path, monkeypatch):
    run(monkeypatch, tmp_path, Metered(), "--daily-request-budget", "5")

    state = tmp_path / "state"
    assert [p.name for p in state.iterdir()] == [groq_run.CHECKPOINT_NAME]  # no temp file left
    raw = (state / groq_run.CHECKPOINT_NAME).read_text()
    for case in load_routing_set():
        assert case.message not in raw
    assert KEY not in raw
    assert oct(state.stat().st_mode & 0o777) == "0o700"


def test_a_failed_write_leaves_the_old_checkpoint_whole(tmp_path, monkeypatch):
    checkpoint = groq_run.Checkpoint.open(tmp_path, {"a": 1})
    checkpoint.routing["x"] = {"ok": True}
    checkpoint.save()
    before = (tmp_path / groq_run.CHECKPOINT_NAME).read_text()
    checkpoint.routing["y"] = {"ok": True}
    monkeypatch.setattr(groq_run.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk")))

    with pytest.raises(OSError):
        checkpoint.save()

    assert (tmp_path / groq_run.CHECKPOINT_NAME).read_text() == before
    assert [p.name for p in tmp_path.iterdir()] == [groq_run.CHECKPOINT_NAME]


def test_batches_fill_whole_units_up_to_either_daily_budget():
    units = [groq_run.Unit("routing", str(i), 1, 100) for i in range(10)]

    assert [len(b) for b in groq_run.pack_batches(units, 450, 800)] == [4, 4, 2]
    assert [len(b) for b in groq_run.pack_batches(units, 10_000, 3)] == [3, 3, 3, 1]
    assert groq_run.pack_batches([], 100, 100) == []


# ---------------------------------------------------------------------------- the size guard


def test_the_real_prompt_sets_fit_the_limit_and_an_oversize_one_is_named(
    tmp_path, monkeypatch, capsys
):
    sizes = groq_run.measure_sizes(
        spike._session_for, load_routing_set()[0], spike.local_label(spike.SPIKE_NOW)
    )
    assert (
        0 < sizes.routing < groq.MAX_REQUEST_TOKENS and 0 < sizes.single < groq.MAX_REQUEST_TOKENS
    )
    assert sizes.over(10) and sizes.over(10_000) == []

    monkeypatch.setattr(groq, "MAX_REQUEST_TOKENS", 1024 + 10)
    code = run(monkeypatch, tmp_path, Metered())

    out = capsys.readouterr().err
    assert code == 2 and "Refused before sending anything" in out
    assert not (tmp_path / "state").exists()


# ----------------------------------------------------------------------------- --check


def test_check_runs_the_tiny_call_and_prints_numbers_and_yes_no_only(tmp_path, monkeypatch, capsys):
    class Check:
        last_rate_limits: dict = {}

        def __init__(self):
            self.n = 0

        def create(self, request):
            self.n += 1
            from assistant.model import calls, say

            reply = calls(("check_tool", {"word": "ok"})) if self.n == 1 else say("fine")
            reply.usage = Usage(input_tokens=20, output_tokens=5)
            return reply

    monkeypatch.setenv("GROQ_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda a, k: groq.GroqModel(_Unused(), clock=None))
    monkeypatch.setattr(groq, "run_check", lambda model: real_run_check(Check()))

    code = main(["--provider", "groq", "--check"])

    out = capsys.readouterr().err
    assert code == 0 and "key accepted: yes" in out and "tokens used: 50" in out
    assert KEY not in out
    assert not (tmp_path / "state").exists()


class _Unused:
    pass


def test_check_exits_nonzero_when_the_call_does_not_work(monkeypatch, capsys):
    class Down:
        last_rate_limits: dict = {}

        def create(self, request):
            raise ModelCallFailed("HTTP 401", status=401, attempts=1)

    monkeypatch.setenv("GROQ_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda a, k: groq.GroqModel(_Unused()))
    monkeypatch.setattr(groq, "run_check", lambda model: real_run_check(Down()))

    assert main(["--provider", "groq", "--check"]) == 1
    assert "key accepted: no" in capsys.readouterr().err


def test_check_is_only_for_groq(capsys):
    assert main(["--check"]) == 2
    assert "--provider groq" in capsys.readouterr().err


# ------------------------------------------------- phases, repeats, measure (scope addition)


def run_phase(monkeypatch, tmp_path, model, *extra, now=DAY1):
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda args, key: model)
    argv = [
        "--provider", "groq",
        "--state-dir", str(tmp_path / "state"), "--out", str(tmp_path / "out"),
        *extra,
    ]  # fmt: skip
    return main(argv, utc_now=lambda: now)


def test_groq_repeats_default_to_one_and_other_providers_keep_three(monkeypatch):
    seen = {}
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda a, k: Metered())
    monkeypatch.setattr(
        spike,
        "_run_groq",
        lambda args, model, stats, name, utc_now: seen.update(r=args.repeats) or 0,
    )

    main(["--provider", "groq"])

    assert seen["r"] == 1
    assert spike.build_parser().get_default("repeats") is None


def test_the_paired_phase_starts_only_after_the_routing_report_is_written(
    tmp_path, monkeypatch, capsys
):
    order = []

    def fake_paired(model, scenarios, repeats, *, stats, progress=None, only=None):
        order.append(("paired", (tmp_path / "out" / "routing-report.md").exists()))
        return [], []

    monkeypatch.setattr(spike, "run_paired", fake_paired)

    code = run_phase(monkeypatch, tmp_path, Metered())

    err = capsys.readouterr().err
    assert code == 0 and order and all(seen_report for _, seen_report in order)
    report = (tmp_path / "out" / "routing-report.md").read_text()
    assert "Routing phase only" in report and "100 of 100 routing cases" in report
    assert "Routing phase complete: accuracy 100.0%" in err
    assert err.index("Routing phase complete") < err.index("[progress] paired")


def test_routing_then_paired_phases_share_one_checkpoint(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(spike, "run_paired", lambda *a, **k: calls.append(k["only"]) or ([], []))
    routing_model = Metered()
    assert run_phase(monkeypatch, tmp_path, routing_model, "--phase", "routing") == 0
    assert routing_model.requests == 100 and not calls
    capsys.readouterr()

    second = Metered()
    code = run_phase(monkeypatch, tmp_path, second, "--phase", "paired")

    err = capsys.readouterr().err
    assert code == 0 and second.requests == 0 and calls
    assert "different run" not in err


def test_routing_only_is_an_alias_for_the_routing_phase_and_both_together_are_refused(
    tmp_path, monkeypatch, capsys
):
    model = Metered()
    assert run_phase(monkeypatch, tmp_path, model, "--routing-only") == 0
    assert model.requests == 100
    assert run_phase(monkeypatch, tmp_path, Metered(), "--routing-only", "--phase", "all") == 2


def test_phase_and_measure_flags_are_only_for_groq(capsys):
    assert main(["--provider", "anthropic", "--phase", "routing"]) == 2
    assert main(["--provider", "anthropic", "--measure"]) == 2
    assert "only for --provider groq" in capsys.readouterr().err


def test_the_plan_uses_measured_tokens_when_a_measure_file_exists(tmp_path, monkeypatch, capsys):
    state = tmp_path / "state"
    groq_run.save_measure(
        state / "measure.json",
        {
            "model": groq.DEFAULT_GROQ_MODEL,
            "routing_tokens_per_call": 1000,
            "paired_tokens_per_call": 2000,
        },
    )

    run_phase(monkeypatch, tmp_path, Metered(), "--phase", "routing")

    err = capsys.readouterr().err
    assert "Tokens per call (measured): 1000 for a routing call, 2000" in err
    assert "Expected total: 100000 tokens in 1 daily batch(es) against the 160000" in err


def test_without_a_measure_file_the_plan_says_the_numbers_are_estimates(
    tmp_path, monkeypatch, capsys
):
    run_phase(monkeypatch, tmp_path, Metered(), "--phase", "routing")

    err = capsys.readouterr().err
    assert "Tokens per call (estimated)" in err and "run --measure for real numbers" in err


def test_a_measure_file_for_another_model_is_refused(tmp_path, monkeypatch, capsys):
    groq_run.save_measure(
        tmp_path / "state" / "measure.json",
        {"model": "other/model", "routing_tokens_per_call": 5, "paired_tokens_per_call": 5},
    )

    code = run_phase(monkeypatch, tmp_path, Metered())

    assert code == 2 and "other/model" in capsys.readouterr().err


def test_load_measure_refuses_bad_numbers_and_returns_none_when_absent(tmp_path):
    path = tmp_path / "m.json"
    assert groq_run.load_measure(path, "m") is None
    groq_run.save_measure(
        path, {"model": "m", "routing_tokens_per_call": 0, "paired_tokens_per_call": 5}
    )
    with pytest.raises(groq_run.MeasureUnusable):
        groq_run.load_measure(path, "m")
    groq_run.save_measure(
        path, {"model": "m", "routing_tokens_per_call": 7, "paired_tokens_per_call": 9}
    )
    assert groq_run.load_measure(path, "m") == groq_run.PerCall(7, 9, "measured")


class MeasureModel:
    """Counts tokens per call: 40 for a small request, 300 for everything else."""

    def __init__(self, fail_after=None):
        self.n, self.fail_after = 0, fail_after
        self.last_rate_limits: dict = {}
        self.inner = oracle()

    def create(self, request):
        from assistant.model import say

        if self.fail_after is not None and self.n >= self.fail_after:
            raise ModelCallFailed("boom")
        self.n += 1
        before = self.n
        self.last_rate_limits = {"remaining-tokens": 8000 - 300 * before, "remaining-requests": 99}
        if request.role == "measure":
            reply = say("ok")
            reply.usage = Usage(input_tokens=40, output_tokens=2, cache_read_input_tokens=30)
            return reply
        reply = self.inner.create(request)
        reply.usage = Usage(input_tokens=300, output_tokens=0)
        return reply


def test_measure_prints_headers_and_per_call_tokens_and_saves_numbers_only(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda a, k: MeasureModel())

    def fake_paired(model, scenarios, repeats, *, stats, **kwargs):
        stats.requests += 2
        stats.tokens += 1000
        return [object()], []

    monkeypatch.setattr(spike, "run_paired", fake_paired)

    code = main(["--provider", "groq", "--measure", "--state-dir", str(tmp_path / "state")])

    err = capsys.readouterr().err
    assert code == 0
    assert "small request 1: prompt tokens 70 (cached 30)" in err
    assert "small request 2:" in err and "before:" in err and "after:" in err
    assert (
        "remaining-tokens=" in err
        and "Measured tokens per call: 300 for a routing" in err
        and "500 for a paired" in err
    )
    saved = json.loads((tmp_path / "state" / "measure.json").read_text())
    assert saved["routing_tokens_per_call"] == 300 and saved["model"] == groq.DEFAULT_GROQ_MODEL
    assert KEY not in json.dumps(saved) + err


def test_a_failed_measure_exits_one_and_saves_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GROQ_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda a, k: MeasureModel(fail_after=1))

    code = main(["--provider", "groq", "--measure", "--state-dir", str(tmp_path / "state")])

    assert code == 1 and "Nothing was saved" in capsys.readouterr().err
    assert not (tmp_path / "state" / "measure.json").exists()
