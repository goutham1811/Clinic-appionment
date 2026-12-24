"""The NVIDIA provider (issue #42 stand-in run): key handling, plain request body, 40/min pace,
the free credits as a clean stop, and the spike wiring. No key, no network."""

import pytest

from assistant import groq_run, nvidia, spike
from assistant.groq import GroqKeyMissing, GroqKeyUnusable, GroqModel, QuotaStop
from assistant.spike import main

from .test_groq_model import REQUEST, APIError, Clock, FakeClient, completion, reply

KEY = "nvapi-test-not-a-real-key-0123456789"


def make(script, **kwargs):
    clock = Clock()
    client = FakeClient(script, clock)
    model = GroqModel(
        client,
        "minimaxai/minimax-m3.1-flash",
        reasoning_effort=None,
        hide_reasoning=False,
        rpm_safe=nvidia.RPM_SAFE,
        clock=clock,
        sleep=clock.sleep,
        secrets=[KEY],
        **kwargs,
    )
    return model, client, clock


def test_the_key_comes_from_the_environment_first_then_the_file(tmp_path):
    key_file = tmp_path / "k"
    key_file.write_text("from-file\n")
    key_file.chmod(0o600)
    assert nvidia.load_nvidia_key({}, key_file) == "from-file"
    assert nvidia.load_nvidia_key({nvidia.NVIDIA_KEY_ENV: " from-env "}, key_file) == "from-env"


def test_a_missing_key_names_what_to_set_and_shows_nothing(tmp_path):
    with pytest.raises(GroqKeyMissing) as err:
        nvidia.load_nvidia_key({}, tmp_path / "absent")
    assert "NVIDIA_API_KEY" in str(err.value) and "absent" in str(err.value)


def test_a_readable_by_others_key_file_or_a_multi_token_key_is_refused(tmp_path):
    key_file = tmp_path / "k"
    key_file.write_text(KEY)
    key_file.chmod(0o644)
    with pytest.raises(GroqKeyUnusable):
        nvidia.load_nvidia_key({}, key_file)
    with pytest.raises(GroqKeyUnusable) as err:
        nvidia.load_nvidia_key({nvidia.NVIDIA_KEY_ENV: "two words"})
    assert "two words" not in str(err.value)


def test_the_default_key_file_and_endpoint_are_the_ones_the_captain_named():
    assert str(nvidia.NVIDIA_KEY_FILE).endswith(".config/clinic-spike/nvidia_api_key")
    assert nvidia.NVIDIA_BASE_URL == "https://integrate.api.nvidia.com/v1"


def test_the_request_body_has_no_groq_only_fields():
    model, client, _ = make([reply(completion("hello"))])
    model.create(REQUEST)
    sent = client.calls[0]
    assert sent["model"] == "minimaxai/minimax-m3.1-flash"
    assert "extra_body" not in sent
    assert sent["tools"][0]["type"] == "function"


def test_the_window_keeps_under_forty_requests_a_minute():
    assert nvidia.RPM_SAFE < 40
    model, client, clock = make([reply(completion()) for _ in range(50)])
    for _ in range(nvidia.RPM_SAFE):
        model.create(REQUEST)
    assert clock.sleeps == []
    model.create(REQUEST)
    assert len(clock.sleeps) == 1 and clock.sleeps[0] > 0


def test_spent_free_credits_stop_the_run_cleanly_and_are_not_retried():
    model, client, _ = make([APIError(402, "payment required")])
    with pytest.raises(QuotaStop) as info:
        model.create(REQUEST)
    assert info.value.status == 402
    assert len(client.calls) == 1


def test_a_plain_rate_limit_429_is_still_retried():
    model, client, _ = make([APIError(429, "slow down"), reply(completion("ok"))])
    assert model.create(REQUEST).text == "ok"
    assert len(client.calls) == 2


def test_the_spike_runs_the_nvidia_provider_and_resumes(monkeypatch, tmp_path):
    from .test_spike_groq import Metered

    monkeypatch.setattr(nvidia, "NVIDIA_KEY_FILE", tmp_path / "none")
    monkeypatch.setattr(groq_run, "DEFAULT_STATE_DIR", tmp_path / "d" / "groq")
    monkeypatch.setenv("NVIDIA_API_KEY", KEY)
    monkeypatch.setattr(spike, "build_model", lambda args, key: Metered())
    argv = ["--provider", "nvidia", "--routing-only", "--state-dir", str(tmp_path / "s")]
    assert main(argv) == 0
    assert main(argv) == 0  # a second run has nothing left to do
    saved = (tmp_path / "s" / groq_run.CHECKPOINT_NAME).read_text()
    assert '"provider": "nvidia"' in saved and KEY not in saved


def test_the_nvidia_default_model_and_state_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(groq_run, "DEFAULT_STATE_DIR", tmp_path / "d" / "groq")
    args = spike.build_parser().parse_args(["--provider", "nvidia"])
    assert spike.model_name(args) == nvidia.DEFAULT_NVIDIA_MODEL
    assert spike._state_dir(args) == tmp_path / "d" / "nvidia"


def test_the_nvidia_plan_prints_no_daily_budget_figure():
    lines = groq_run.format_plan(
        model="m",
        units=[],
        done=0,
        token_budget=nvidia.NO_DAILY_LIMIT,
        request_budget=nvidia.NO_DAILY_LIMIT,
        per_call=groq_run.PerCall(7, 9, "measured"),
        limits=False,
    )
    assert str(nvidia.NO_DAILY_LIMIT) not in "\n".join(lines)


def test_the_quota_stop_names_the_provider():
    stop = groq_run.Stop("quota", 1, 2, 3, "later")
    assert "NVIDIA reported" in groq_run.stop_message(stop, "NVIDIA")
    assert "Groq" not in groq_run.stop_message(stop, "NVIDIA")
    assert "Groq reported" in groq_run.stop_message(stop)
