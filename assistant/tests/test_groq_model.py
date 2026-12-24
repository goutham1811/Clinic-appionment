"""The Groq adapter (issue #91): mapping, retries, pacing, size guard, key hygiene.

No key, no network, no real sleeping: the client is a fake with the shape of the openai SDK's
``chat.completions.with_raw_response.create``, and the clock and sleep are injected.
"""

import json
from types import SimpleNamespace as NS

import pytest

from assistant import groq
from assistant.groq import (
    GroqKeyMissing,
    GroqKeyUnusable,
    GroqModel,
    QuotaStop,
    RequestTooLarge,
    load_groq_key,
    parse_duration_s,
    run_check,
)
from assistant.model import ModelCallFailed, ModelRequest, RunLimitReached

KEY = "gsk_test_not_a_real_key_0123456789"
TOOL = {
    "name": "lookup",
    "description": "Look something up.",
    "input_schema": {"type": "object", "properties": {"q": {"type": "string"}}},
}
REQUEST = ModelRequest("orchestrator", "Be brief.", [TOOL], [{"role": "user", "content": "hi"}])


class Clock:
    def __init__(self):
        self.now = 100.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)


class APIError(Exception):
    """The shape of openai.APIStatusError: status_code, message, body, response.headers."""

    def __init__(self, status, message="boom", headers=None):
        super().__init__(f"Error code: {status}")
        self.status_code, self.message = status, message
        self.body = {"error": {"message": message, "type": "x"}}
        self.response = NS(headers=headers or {})


class Timeout(Exception):
    pass


Timeout.__name__ = "APITimeoutError"


class ConnectionDrop(Exception):
    """The shape of openai.APIConnectionError: no status code, no body."""


ConnectionDrop.__name__ = "APIConnectionError"


def completion(text="ok", calls=(), finish="stop", usage=(10, 5)):
    tool_calls = [
        NS(id=cid, type="function", function=NS(name=name, arguments=json.dumps(args)))
        for cid, name, args in calls
    ]
    message = NS(content=text, tool_calls=tool_calls or None, reasoning=None)
    return NS(
        choices=[NS(message=message, finish_reason="tool_calls" if calls else finish)],
        usage=NS(prompt_tokens=usage[0], completion_tokens=usage[1], prompt_tokens_details=None),
    )


def reply(body, headers=None):
    return NS(headers=headers or {}, parse=lambda: body)


class FakeClient:
    def __init__(self, script, clock=None):
        self.script, self.clock, self.calls = list(script), clock, []
        raw = NS(create=self._create)
        self.chat = NS(completions=NS(with_raw_response=raw))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        step = self.script.pop(0)
        if isinstance(step, tuple):
            exc, seconds = step
            self.clock.now += seconds
            raise exc
        if isinstance(step, Exception):
            raise step
        if self.clock:
            self.clock.now += 0.5
        return step


def make(script, **kwargs):
    clock = Clock()
    client = FakeClient(script, clock)
    model = GroqModel(client, clock=clock, sleep=clock.sleep, secrets=[KEY], **kwargs)
    return model, client, clock


# ---------------------------------------------------------------------------- the key


def test_the_key_comes_from_the_environment_first_then_the_file(tmp_path):
    key_file = tmp_path / "k"
    key_file.write_text("from-file\n")
    key_file.chmod(0o600)
    assert load_groq_key({"GROQ_API_KEY": " from-env "}, key_file) == "from-env"
    assert load_groq_key({}, key_file) == "from-file"


def test_a_missing_or_empty_key_says_what_to_do_and_shows_nothing(tmp_path):
    key_file = tmp_path / "k"
    with pytest.raises(GroqKeyMissing, match="GROQ_API_KEY"):
        load_groq_key({}, key_file)
    key_file.write_text("  \n")
    key_file.chmod(0o600)
    with pytest.raises(GroqKeyMissing):
        load_groq_key({"GROQ_API_KEY": "  "}, key_file)


def test_a_key_file_other_users_can_read_is_refused(tmp_path):
    key_file = tmp_path / "k"
    key_file.write_text(KEY)
    key_file.chmod(0o644)
    with pytest.raises(GroqKeyUnusable, match="chmod 600") as info:
        load_groq_key({}, key_file)
    assert KEY not in str(info.value)


def test_a_value_that_is_not_one_token_is_refused_without_echoing_it(tmp_path):
    with pytest.raises(GroqKeyUnusable) as info:
        load_groq_key({"GROQ_API_KEY": "two words secret"}, tmp_path / "none")
    assert "secret" not in str(info.value)


def test_the_default_key_file_and_model_are_the_ones_the_captain_named():
    assert str(groq.GROQ_KEY_FILE).endswith(".config/clinic-spike/groq_api_key")
    assert groq.DEFAULT_GROQ_MODEL == "openai/gpt-oss-120b"


# ----------------------------------------------------------------------------- mapping


def test_a_request_is_pinned_to_the_model_with_low_reasoning_and_function_tools():
    model, client, _ = make([reply(completion("hello"))])

    out = model.create(REQUEST)

    sent = client.calls[0]
    assert sent["model"] == "openai/gpt-oss-120b"
    assert sent["extra_body"]["reasoning_effort"] == "low"
    assert sent["max_completion_tokens"] == 1024 and "max_tokens" not in sent
    assert sent["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "lookup",
                "description": "Look something up.",
                "parameters": TOOL["input_schema"],
            },
        }
    ]
    assert sent["messages"][0] == {"role": "system", "content": "Be brief."}
    assert sent["timeout"] == 60.0
    assert out.text == "hello" and out.stop_reason == "end_turn"
    assert out.usage.input_tokens == 10 and out.usage.output_tokens == 5


def test_a_tool_call_comes_back_and_its_result_is_sent_as_a_tool_message():
    first = completion("", calls=[("call_1", "lookup", {"q": "x"})])
    model, client, _ = make([reply(first), reply(completion("done"))])
    out = model.create(REQUEST)
    assert out.stop_reason == "tool_use"
    assert [(u.id, u.name, u.input) for u in out.tool_uses] == [("call_1", "lookup", {"q": "x"})]

    history = [
        *REQUEST.messages,
        {"role": "assistant", "content": out.raw_content},
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "call_1", "content": '{"a": 1}'}],
        },
    ]
    model.create(ModelRequest("orchestrator", "Be brief.", [TOOL], history))

    messages = client.calls[1]["messages"]
    assert messages[2]["role"] == "assistant"
    assert messages[2]["tool_calls"][0]["function"]["arguments"] == '{"q": "x"}'
    assert "reasoning" not in messages[2]
    assert messages[3] == {"role": "tool", "tool_call_id": "call_1", "content": '{"a": 1}'}


def test_an_unknown_tool_call_id_in_a_result_is_refused_before_sending():
    model, client, _ = make([])
    history = [
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "nope", "content": "x"}],
        }
    ]
    with pytest.raises(ValueError):
        model.create(ModelRequest("single", "s", [], history))
    assert client.calls == []


def test_malformed_tool_arguments_fail_the_call_without_echoing_them():
    bad = completion("", calls=[("c", "lookup", {})])
    bad.choices[0].message.tool_calls[0].function.arguments = "{not json SECRET"
    model, _, _ = make([reply(bad)])
    with pytest.raises(ModelCallFailed) as info:
        model.create(REQUEST)
    assert "SECRET" not in str(info.value)


# ----------------------------------------------------------------------- the size guard


def test_a_request_over_the_token_limit_is_refused_before_anything_is_sent():
    model, client, _ = make([], max_request_tokens=300)
    big = ModelRequest("orchestrator", "x" * 4000, [TOOL], [{"role": "user", "content": "hi"}])

    with pytest.raises(RequestTooLarge) as info:
        model.create(big)

    text = str(info.value)
    assert client.calls == []
    assert "orchestrator" in text and "system prompt" in text and "tool definitions" in text
    assert "Nothing was sent" in text
    assert info.value.estimate > 300


def test_the_estimate_counts_the_prompt_the_tools_and_the_history():
    small = groq.estimate_tokens("a", [], [{"role": "user", "content": "b"}])
    bigger = groq.estimate_tokens("a" * 300, [TOOL], [{"role": "user", "content": "b" * 300}])
    assert 0 < small < bigger


# ------------------------------------------------------------------ retries and pacing


def test_a_minute_limit_429_waits_for_retry_after_and_keeps_the_wait_out_of_latency():
    err = APIError(429, "Rate limit reached (TPM)", {"retry-after": "7"})
    model, client, clock = make([err, reply(completion("ok"))])

    out = model.create(REQUEST)

    assert out.attempts == 2 and len(client.calls) == 2
    assert clock.sleeps == [7.0]
    assert out.backoff_s == 7.0 and out.latency_s == 0.5


def test_a_daily_quota_429_stops_cleanly_and_is_never_retried():
    err = APIError(
        429,
        "Rate limit reached for model in organization on tokens per day (TPD): Limit 200000",
        {"retry-after": "3600"},
    )
    model, client, clock = make([err])

    with pytest.raises(QuotaStop) as info:
        model.create(REQUEST)

    assert len(client.calls) == 1 and clock.sleeps == []
    assert info.value.reset_s == 3600.0 and info.value.stop_reason == "quota"
    assert isinstance(info.value, RunLimitReached)
    assert not info.value.timed_out and info.value.timeouts == 0


def test_a_known_empty_daily_request_count_stops_before_sending_another():
    ok = reply(
        completion(),
        {"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "2m59.5s"},
    )
    model, client, _ = make([ok])
    model.create(REQUEST)

    with pytest.raises(QuotaStop) as info:
        model.create(REQUEST)

    assert len(client.calls) == 1 and info.value.reset_s == pytest.approx(179.5)


def test_headers_pace_the_next_request_when_the_minute_is_nearly_spent():
    ok = reply(
        completion(),
        {"x-ratelimit-remaining-tokens": "100", "x-ratelimit-reset-tokens": "12.5s"},
    )
    model, _, clock = make([ok, reply(completion())])
    model.create(REQUEST)

    model.create(REQUEST)

    assert clock.sleeps == [pytest.approx(12.5 + groq.PACE_MARGIN_S)]


def test_plenty_of_tokens_left_means_no_pacing_sleep():
    ok = reply(
        completion(), {"x-ratelimit-remaining-tokens": "7000", "x-ratelimit-reset-tokens": "1s"}
    )
    model, _, clock = make([ok, reply(completion())])
    model.create(REQUEST)
    model.create(REQUEST)
    assert clock.sleeps == []


def test_the_adapter_keeps_its_own_window_under_thirty_requests_a_minute():
    model, client, clock = make([reply(completion()) for _ in range(40)])
    for _ in range(groq.RPM_SAFE):
        model.create(REQUEST)
    assert clock.sleeps == []

    model.create(REQUEST)

    assert len(clock.sleeps) == 1 and clock.sleeps[0] > 0
    assert len(client.calls) == groq.RPM_SAFE + 1


def test_a_server_error_is_retried_a_bounded_number_of_times_then_fails():
    model, client, clock = make([APIError(503) for _ in range(5)])

    with pytest.raises(ModelCallFailed) as info:
        model.create(REQUEST)

    assert len(client.calls) == 5 and info.value.attempts == 5 and info.value.status == 503
    assert clock.sleeps == [1.0, 2.0, 4.0, 8.0]


@pytest.mark.parametrize("place", ["response", "choice"])
@pytest.mark.parametrize(("code", "status"), [(502, 502), ("502", None), (True, None)])
def test_an_error_beside_a_reply_fails_the_call_without_the_providers_text(place, code, status):
    body = completion("partial", calls=[("c1", "find", {})])
    target = body if place == "response" else body.choices[0]
    target.error = {"code": code, "message": "provider words"}
    model, client, _ = make([reply(body)])
    with pytest.raises(ModelCallFailed) as info:
        model.create(REQUEST)
    assert len(client.calls) == 1 and info.value.status == status
    assert "provider words" not in str(info.value)


def test_a_null_error_field_is_not_an_error():
    body = completion("ok")
    body.error = body.choices[0].error = None
    model, _, _ = make([reply(body)])
    assert model.create(REQUEST).text == "ok"


def test_a_bad_request_is_not_retried():
    model, client, _ = make([APIError(400, "unsupported field")])
    with pytest.raises(ModelCallFailed) as info:
        model.create(REQUEST)
    assert len(client.calls) == 1 and info.value.status == 400 and not info.value.retryable


def test_a_timeout_is_counted_apart_from_the_backoff_and_retried():
    model, _, clock = make([(Timeout("t"), 60.0), reply(completion())])

    out = model.create(REQUEST)

    assert out.timeouts == 1 and out.timeout_wait_s == 60.0
    assert out.backoff_s == 1.0 and out.latency_s == 0.5


def test_the_run_budget_shortens_the_timeout_and_stops_a_run_with_none_left():
    model, client, _ = make([reply(completion())])
    model.bind_budget(lambda: 5.0)
    model.create(REQUEST)
    assert client.calls[0]["timeout"] == 5.0

    model.bind_budget(lambda: 0.0)
    with pytest.raises(RunLimitReached):
        model.create(REQUEST)
    assert len(client.calls) == 1


def test_a_second_call_while_one_is_in_flight_raises():
    holder = {}

    class Reentrant(FakeClient):
        def _create(self, **kwargs):
            with pytest.raises(RuntimeError, match="one request at a time"):
                holder["model"].create(REQUEST)
            return reply(completion())

    clock = Clock()
    model = GroqModel(Reentrant([], clock), clock=clock, sleep=clock.sleep)
    holder["model"] = model
    model.create(REQUEST)


def test_the_key_is_scrubbed_from_a_failure_and_never_shown_by_repr():
    model, _, _ = make([APIError(401, f"bad key {KEY} and {KEY[::-1]}")])
    with pytest.raises(ModelCallFailed) as info:
        model.create(REQUEST)
    assert KEY not in str(info.value) and info.value.__cause__ is None
    assert KEY not in repr(model)


def test_durations_in_groq_formats_are_read():
    assert parse_duration_s("2m59.56s") == pytest.approx(179.56)
    assert parse_duration_s("7.66s") == pytest.approx(7.66)
    assert parse_duration_s("1h2m3s") == 3723
    assert parse_duration_s("45") == 45
    assert parse_duration_s("soon") is None


# ------------------------------------------------------------------------------ --check


def test_the_check_makes_two_tiny_requests_and_reports_numbers_and_yes_no_only():
    first = completion("", calls=[("c1", "check_tool", {"word": "ok"})])
    headers = {"x-ratelimit-remaining-tokens": "7900", "x-ratelimit-reset-tokens": "1s"}
    model, client, _ = make([reply(first, headers), reply(completion("fine"), headers)])

    result = run_check(model)

    assert result.ok and result.tokens == 30 and len(client.calls) == 2
    assert result.rate_limits["x-ratelimit-remaining-tokens"] == "7900"
    assert [t["function"]["name"] for t in client.calls[0]["tools"]] == ["check_tool"]


def test_the_check_reports_a_rejected_key_without_the_key_or_a_raise():
    model, _, _ = make([APIError(401, f"Invalid API key {KEY}")])
    result = run_check(model)
    assert not result.ok and not result.key_works
    assert KEY not in (result.problem or "")


def test_the_check_notices_a_reply_with_no_tool_call():
    model, _, _ = make([reply(completion("no tool"))])
    result = run_check(model)
    assert result.key_works and not result.tool_call_returned and not result.ok


def test_two_requests_that_differ_only_in_the_conversation_share_a_serialised_prefix():
    tools = [
        TOOL,
        {"name": "other", "description": "d", "input_schema": {"type": "object", "properties": {}}},
    ]
    first = ModelRequest("a", "Be brief.", tools, [{"role": "user", "content": "one"}])
    second = ModelRequest(
        "a",
        "Be brief.",
        [dict(reversed(list(t.items()))) for t in tools],  # same tools, keys in another order
        [{"role": "user", "content": "two, and quite different"}],
    )

    def wire(request):
        body = groq.build_payload(request, "m", max_output_tokens=64, reasoning_effort="low")
        assert list(body)[:3] == ["model", "tools", "messages"]
        return json.dumps(body), body

    one, body_one = wire(first)
    two, body_two = wire(second)
    system = json.dumps(body_one["messages"][0])
    cut = one.index(system) + len(system)
    assert one[:cut] == two[:cut]
    assert one != two


def test_a_dropped_connection_with_no_status_is_retried_and_counted_as_backoff():
    model, client, clock = make([ConnectionDrop("Connection error."), reply(completion())])

    out = model.create(REQUEST)

    assert len(client.calls) == 2 and out.attempts == 2
    assert out.backoff_s == 1.0 and out.timeouts == 0
    assert clock.sleeps == [1.0]


def test_a_connection_that_keeps_dropping_fails_after_the_bounded_attempts():
    model, client, _ = make([ConnectionDrop("x")] * 5)

    with pytest.raises(ModelCallFailed) as info:
        model.create(REQUEST)

    assert len(client.calls) == 5 and info.value.attempts == 5 and info.value.retryable
