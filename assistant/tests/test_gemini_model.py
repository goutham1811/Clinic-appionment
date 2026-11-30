"""The Gemini adapter, checked with a fake client (no key, no network).

One test class at the end drives the real google-genai SDK against a loopback server, to prove
the request we send and the way we read the reply, as the Anthropic adapter's tests do.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from assistant.gemini import (
    GEMINI_KEY_FILE,
    GeminiKeyMissing,
    GeminiKeyUnusable,
    GeminiModel,
    ModelCallFailed,
    load_gemini_key,
    redact,
)
from assistant.model import ModelRequest, ToolUse, Usage
from assistant.tools import tools_for

KEY = "AIzaSy-fake-key-for-tests-0123456789"

TOOLS = [
    {
        "name": "delegate",
        "description": "Hand over.",
        "input_schema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "enum": ["booking", "faq"]},
                "entities": {
                    "type": "object",
                    "properties": {"branch": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
            "required": ["agent"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_branches",
        "description": "No arguments.",
        "input_schema": {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
    },
]
REQUEST = ModelRequest(
    role="orchestrator",
    system="SYSTEM",
    tools=TOOLS,
    messages=[{"role": "user", "content": "hello"}],
    max_tokens=321,
)


# ----------------------------------------------------------------------------------- fakes


def text_part(text, *, thought=False):
    return SimpleNamespace(
        text=text, thought=thought or None, function_call=None, thought_signature=None
    )


def call_part(name, args, *, id=None, signature=None):
    return SimpleNamespace(
        text=None,
        thought=None,
        function_call=SimpleNamespace(id=id, name=name, args=args),
        thought_signature=signature,
    )


def response(parts, *, finish="STOP", usage=None):
    usage = usage or SimpleNamespace(
        prompt_token_count=11,
        candidates_token_count=7,
        thoughts_token_count=0,
        cached_content_token_count=0,
        tool_use_prompt_token_count=None,
        total_token_count=18,
    )
    return SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=SimpleNamespace(role="model", parts=parts), finish_reason=finish
            )
        ],
        usage_metadata=usage,
        prompt_feedback=None,
    )


class FakeAPIError(Exception):
    """The shape of google.genai.errors.APIError: code, status, message, details."""

    def __init__(self, code, status, message="quota", details=None):
        super().__init__(f"{code} {status}. {message}")
        self.code, self.status, self.message = code, status, message
        self.details = {
            "error": {"code": code, "status": status, "message": message, "details": details or []}
        }


def retry_info(delay):
    return {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay}


def quota_failure(quota_id):
    return {
        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
        "violations": [{"quotaMetric": "generate_content_free_tier_requests", "quotaId": quota_id}],
    }


class FakeClient:
    """Plays a script of responses and errors; keeps every call and how many ran at once."""

    def __init__(self, script, clock=None):
        self.script = list(script)
        self.calls = []
        self.in_flight = 0
        self.max_in_flight = 0
        self.clock = clock
        self.models = self
        self.on_call = None

    def generate_content(self, *, model, contents, config):
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            self.calls.append({"model": model, "contents": contents, "config": config})
            if self.on_call:
                self.on_call()
            step = self.script.pop(0)
            if self.clock:
                self.clock.advance(step[1] if isinstance(step, tuple) else 0.25)
            step = step[0] if isinstance(step, tuple) else step
            if isinstance(step, Exception):
                raise step
            return step
        finally:
            self.in_flight -= 1


class Clock:
    def __init__(self):
        self.now = 100.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds

    def sleep(self, seconds):
        self.sleeps.append(seconds)  # a fake sleep: nothing waits, and the clock does not move


def make(script, **kwargs):
    clock = Clock()
    client = FakeClient(script, clock)
    model = GeminiModel(
        client, "gemini-test", clock=clock, sleep=clock.sleep, secrets=[KEY], **kwargs
    )
    return model, client, clock


# --------------------------------------------------------------- mapping: request out


def test_the_request_maps_system_tools_and_messages_to_gemini_form():
    model, client, _ = make([response([text_part("Hi")])])

    model.create(REQUEST)

    [call] = client.calls
    assert call["model"] == "gemini-test"
    config = call["config"]
    assert config["system_instruction"] == "SYSTEM"
    assert config["automatic_function_calling"] == {"disable": True}
    declarations = config["tools"][0]["function_declarations"]
    assert [d["name"] for d in declarations] == ["delegate", "list_branches"]
    delegate = declarations[0]["parameters_json_schema"]
    assert delegate["required"] == ["agent"]
    assert delegate["properties"]["agent"]["enum"] == ["booking", "faq"]
    assert "additionalProperties" not in json.dumps(declarations)  # not in Gemini's schema subset
    assert "parameters_json_schema" not in declarations[1]  # a tool with no arguments has none
    assert call["contents"] == [{"role": "user", "parts": [{"text": "hello"}]}]


def test_every_real_spike_tool_maps_without_error():
    every = [*tools_for("orchestrator"), *tools_for("booking")]
    model, client, _ = make([response([text_part("Hi")])])

    model.create(ModelRequest("booking", "S", every, [{"role": "user", "content": "x"}]))

    declared = client.calls[0]["config"]["tools"][0]["function_declarations"]
    assert {d["name"] for d in declared} == {t["name"] for t in every}


def test_a_request_with_no_tools_sends_no_tools_block():
    model, client, _ = make([response([text_part("Hi")])])

    model.create(ModelRequest("single", "S", [], [{"role": "user", "content": "x"}]))

    assert "tools" not in client.calls[0]["config"]


# ---------------------------------------------------------------- mapping: reply back


def test_a_reply_with_text_and_a_tool_call_maps_to_text_tool_uses_usage_and_latency():
    parts = [
        text_part("Checking."),
        call_part("delegate", {"agent": "booking"}, id="srv-1"),
    ]
    usage = SimpleNamespace(
        prompt_token_count=100,
        candidates_token_count=7,
        thoughts_token_count=5,
        cached_content_token_count=40,
        tool_use_prompt_token_count=None,
        total_token_count=112,
    )
    model, _, _ = make([(response(parts, usage=usage), 1.5)])

    reply = model.create(REQUEST)

    assert reply.text == "Checking."
    assert reply.tool_uses == [ToolUse("srv-1", "delegate", {"agent": "booking"})]
    assert reply.stop_reason == "tool_use"
    # prompt tokens include the cached ones; thinking tokens are billed as output
    assert reply.usage == Usage(input_tokens=60, output_tokens=12, cache_read_input_tokens=40)
    assert reply.usage.total == 112
    assert reply.latency_s == pytest.approx(1.5)
    assert reply.backoff_s == 0.0 and reply.attempts == 1


def test_thought_parts_are_kept_for_the_history_but_not_shown_as_text():
    parts = [text_part("internal reasoning", thought=True), text_part("Hello there.")]
    model, _, _ = make([response(parts)])

    reply = model.create(REQUEST)

    assert reply.text == "Hello there."
    assert reply.stop_reason == "end_turn"
    assert reply.raw_content.parts == parts


def test_a_call_with_no_server_id_gets_a_unique_local_id_and_a_missing_usage_block_is_zero():
    first = response([call_part("list_branches", None), call_part("list_branches", {})])
    first.usage_metadata = None
    model, _, _ = make([first])

    reply = model.create(REQUEST)

    assert [u.name for u in reply.tool_uses] == ["list_branches", "list_branches"]
    assert len({u.id for u in reply.tool_uses}) == 2
    assert all(u.input == {} for u in reply.tool_uses)
    assert reply.usage == Usage()


def test_a_reply_cut_off_by_the_token_limit_says_so():
    model, _, _ = make([response([text_part("partial")], finish="MAX_TOKENS")])

    assert model.create(REQUEST).stop_reason == "max_tokens"


@pytest.mark.parametrize("bad", ["no candidates", "blocked"])
def test_a_reply_with_nothing_usable_is_a_failure_that_is_not_retried(bad):
    empty = SimpleNamespace(candidates=[], usage_metadata=None, prompt_feedback=None)
    if bad == "blocked":
        empty.prompt_feedback = SimpleNamespace(block_reason="SAFETY")
    model, client, clock = make([empty, response([text_part("never reached")])])

    with pytest.raises(ModelCallFailed) as caught:
        model.create(REQUEST)

    assert len(client.calls) == 1 and clock.sleeps == []
    assert caught.value.attempts == 1


# ------------------------------------------------------ the history round trip (tool results)


def test_the_assistant_turn_and_tool_results_go_back_to_gemini_unchanged():
    signed = call_part("delegate", {"agent": "booking"}, id="srv-1", signature=b"sig-bytes")
    unsigned = call_part("list_branches", {}, id=None)
    first_parts = [text_part("Checking."), signed, unsigned]
    model, client, _ = make([response(first_parts), response([text_part("Done.")])])
    first = model.create(REQUEST)
    delegate_id, branches_id = (use.id for use in first.tool_uses)

    history = [
        *REQUEST.messages,
        {"role": "assistant", "content": first.raw_content},
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": delegate_id, "content": '{"result": "ok"}'},
                {"type": "tool_result", "tool_use_id": branches_id, "content": "plain words"},
            ],
        },
        {"role": "user", "content": "Call submit_result now."},
    ]
    model.create(ModelRequest("orchestrator", "SYSTEM", TOOLS, history))

    contents = client.calls[1]["contents"]
    assert [c["role"] for c in contents] == ["user", "model", "user", "user"]
    assert contents[1]["parts"] == first_parts  # the very parts, so thought signatures survive
    assert contents[1]["parts"][1].thought_signature == b"sig-bytes"
    assert contents[2]["parts"] == [
        {"function_response": {"id": "srv-1", "name": "delegate", "response": {"result": "ok"}}},
        {"function_response": {"name": "list_branches", "response": {"output": "plain words"}}},
    ]  # an id is echoed only when the server issued it; a non-JSON result becomes {"output": ...}
    assert contents[3] == {"role": "user", "parts": [{"text": "Call submit_result now."}]}


def test_a_tool_result_for_an_unknown_call_is_refused_before_any_request():
    model, client, _ = make([response([text_part("x")])])
    history = [
        *REQUEST.messages,
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "nope", "content": "{}"}],
        },
    ]

    with pytest.raises(ValueError, match="nope"):
        model.create(ModelRequest("orchestrator", "S", TOOLS, history))

    assert client.calls == []


# --------------------------------------------------------------------- retry with backoff


def test_a_429_is_retried_after_the_server_retry_delay_and_the_wait_is_not_latency():
    limited = FakeAPIError(429, "RESOURCE_EXHAUSTED", details=[retry_info("34.5s")])
    model, client, clock = make([(limited, 9.0), (response([text_part("ok")]), 0.5)])

    reply = model.create(REQUEST)

    assert clock.sleeps == [34.5]
    assert reply.text == "ok" and reply.attempts == 2
    assert reply.backoff_s == 34.5
    assert reply.latency_s == pytest.approx(0.5)  # the successful request only
    assert len(client.calls) == 2


def test_a_503_is_retried_with_exponential_backoff_and_no_server_delay():
    down = FakeAPIError(503, "UNAVAILABLE", "overloaded")
    model, _, clock = make([down, down, down, response([text_part("ok")])])

    reply = model.create(REQUEST)

    assert clock.sleeps == [1.0, 2.0, 4.0]
    assert reply.backoff_s == 7.0 and reply.attempts == 4


def test_the_wait_is_the_longer_of_the_server_delay_and_the_backoff():
    short = FakeAPIError(429, "RESOURCE_EXHAUSTED", details=[retry_info("0.2s")])
    long = FakeAPIError(429, "RESOURCE_EXHAUSTED", details=[retry_info("10s")])
    model, _, clock = make([short, short, long, response([text_part("ok")])])

    model.create(REQUEST)

    assert clock.sleeps == [1.0, 2.0, 10.0]  # 0.2 < 1, 0.2 < 2, 10 > 4


def test_a_retry_after_header_is_honoured_when_the_body_has_no_delay():
    limited = FakeAPIError(429, "RESOURCE_EXHAUSTED")
    limited.response = SimpleNamespace(headers={"retry-after": "12"})
    model, _, clock = make([limited, response([text_part("ok")])])

    model.create(REQUEST)

    assert clock.sleeps == [12.0]


def test_giving_up_after_the_bounded_attempts_raises_a_failure_with_the_time_spent_waiting():
    limited = FakeAPIError(429, "RESOURCE_EXHAUSTED")
    model, client, clock = make([limited] * 10, max_attempts=3)

    with pytest.raises(ModelCallFailed) as caught:
        model.create(REQUEST)

    assert len(client.calls) == 3 and clock.sleeps == [1.0, 2.0]
    failure = caught.value
    assert failure.attempts == 3 and failure.backoff_s == 3.0
    assert failure.status == 429 and failure.retryable
    assert "429" in str(failure) and "3 attempts" in str(failure)


@pytest.mark.parametrize("code, status", [(400, "INVALID_ARGUMENT"), (403, "PERMISSION_DENIED"),
                                          (404, "NOT_FOUND")])  # fmt: skip
def test_other_errors_are_not_retried(code, status):
    model, client, clock = make([FakeAPIError(code, status), response([text_part("no")])])

    with pytest.raises(ModelCallFailed) as caught:
        model.create(REQUEST)

    assert len(client.calls) == 1 and clock.sleeps == []
    assert not caught.value.retryable and caught.value.status == code


def test_a_daily_quota_is_not_retried_because_waiting_cannot_clear_it():
    daily = FakeAPIError(
        429,
        "RESOURCE_EXHAUSTED",
        details=[
            quota_failure("GenerateRequestsPerDayPerProjectPerModel-FreeTier"),
            retry_info("20s"),
        ],
    )
    model, client, clock = make([daily, response([text_part("no")])])

    with pytest.raises(ModelCallFailed) as caught:
        model.create(REQUEST)

    assert len(client.calls) == 1 and clock.sleeps == []
    assert "daily" in str(caught.value).lower()


def test_a_server_delay_longer_than_the_cap_is_a_failure_not_a_long_sleep():
    limited = FakeAPIError(429, "RESOURCE_EXHAUSTED", details=[retry_info("3600s")])
    model, client, clock = make([limited, response([text_part("no")])], max_wait_s=120)

    with pytest.raises(ModelCallFailed):
        model.create(REQUEST)

    assert len(client.calls) == 1 and clock.sleeps == []


def test_the_backoff_is_capped():
    down = FakeAPIError(503, "UNAVAILABLE")
    model, _, clock = make([down] * 5 + [response([text_part("ok")])],
                           max_attempts=6, max_wait_s=5)  # fmt: skip

    model.create(REQUEST)

    assert clock.sleeps == [1.0, 2.0, 4.0, 5.0, 5.0]


# ---------------------------------------------------------------- strictly one at a time


def test_a_second_request_while_one_is_in_flight_is_refused():
    model, client, _ = make([response([text_part("ok")])])
    refused = []

    def reenter():
        try:
            model.create(REQUEST)
        except RuntimeError as exc:
            refused.append(str(exc))

    client.on_call = reenter

    model.create(REQUEST)

    assert len(refused) == 1 and "one request at a time" in refused[0]
    assert client.max_in_flight == 1 and len(client.calls) == 1


def test_a_request_from_another_thread_is_refused_while_a_retry_wait_is_in_progress():
    limited = FakeAPIError(429, "RESOURCE_EXHAUSTED")
    clock = Clock()
    waiting, release, outcome = threading.Event(), threading.Event(), []

    def slow_sleep(seconds):
        waiting.set()
        release.wait(5)

    client = FakeClient([limited, response([text_part("ok")])], clock)
    model = GeminiModel(client, "gemini-test", clock=clock, sleep=slow_sleep)
    worker = threading.Thread(target=lambda: outcome.append(model.create(REQUEST)))
    worker.start()
    assert waiting.wait(5)

    with pytest.raises(RuntimeError, match="one request at a time"):
        model.create(REQUEST)  # the first call is still inside its retry wait

    release.set()
    worker.join(5)
    assert outcome and client.max_in_flight == 1


def test_the_lock_is_released_after_a_failure():
    model, client, _ = make([FakeAPIError(400, "INVALID_ARGUMENT"), response([text_part("ok")])])

    with pytest.raises(ModelCallFailed):
        model.create(REQUEST)

    assert model.create(REQUEST).text == "ok"


# ------------------------------------------------------------------------- the key


def write_key_file(path, text, mode=0o600):
    path.write_text(text)
    path.chmod(mode)
    return path


def test_the_key_comes_from_the_environment_first(tmp_path):
    key_file = write_key_file(tmp_path / "key", "file-key\n")

    assert load_gemini_key({"GEMINI_API_KEY": f"  {KEY}\n"}, key_file) == KEY


def test_the_key_falls_back_to_the_file(tmp_path):
    key_file = write_key_file(tmp_path / "key", f"{KEY}\n")

    assert load_gemini_key({}, key_file) == KEY
    assert load_gemini_key({"GEMINI_API_KEY": "  "}, key_file) == KEY  # blank means unset


def test_the_default_key_file_is_under_the_home_config_directory():
    assert Path("~/.config/clinic-spike/gemini_api_key").expanduser() == GEMINI_KEY_FILE


def test_a_missing_key_gives_a_message_that_says_where_to_put_it(tmp_path):
    with pytest.raises(GeminiKeyMissing) as caught:
        load_gemini_key({}, tmp_path / "absent")

    message = str(caught.value)
    assert "GEMINI_API_KEY" in message and str(tmp_path / "absent") in message
    assert "outside" in message  # set it in your own terminal, not in the assistant chat


@pytest.mark.parametrize("content", ["", "\n", "  \n\t\n"])
@pytest.mark.parametrize("mode", [0o600, 0o664])
def test_an_empty_or_blank_key_file_counts_as_missing_whatever_its_mode(tmp_path, content, mode):
    key_file = write_key_file(tmp_path / "key", content, mode)

    for env in ({}, {"GEMINI_API_KEY": ""}, {"GEMINI_API_KEY": "   "}):
        with pytest.raises(GeminiKeyMissing) as caught:
            load_gemini_key(env, key_file)
        assert not isinstance(caught.value, GeminiKeyUnusable)
        assert "set GEMINI_API_KEY or put the key in" in str(caught.value)
        assert str(key_file) in str(caught.value)


@pytest.mark.parametrize("mode", [0o664, 0o640, 0o604, 0o644, 0o666, 0o660])
def test_a_key_file_that_group_or_others_can_read_is_refused_with_the_chmod_to_run(tmp_path, mode):
    key_file = write_key_file(tmp_path / "key", f"{KEY}\n", mode)

    with pytest.raises(GeminiKeyUnusable) as caught:
        load_gemini_key({}, key_file)

    message = str(caught.value)
    assert f"chmod 600 {key_file}" in message
    assert KEY not in message


@pytest.mark.parametrize("mode", [0o600, 0o400])
def test_an_owner_only_key_file_is_accepted(tmp_path, mode):
    assert load_gemini_key({}, write_key_file(tmp_path / "key", KEY, mode)) == KEY


def test_the_file_mode_does_not_matter_when_the_key_comes_from_the_environment(tmp_path):
    key_file = write_key_file(tmp_path / "key", "ignored", 0o666)

    assert load_gemini_key({"GEMINI_API_KEY": KEY}, key_file) == KEY


@pytest.mark.parametrize("junk", ["two words", f"{KEY}\nsecond line", "a" * 300])
def test_a_value_that_is_not_one_token_is_refused_without_echoing_it(tmp_path, junk):
    key_file = write_key_file(tmp_path / "key", junk)

    for env in ({}, {"GEMINI_API_KEY": junk}):
        with pytest.raises(GeminiKeyUnusable) as caught:
            load_gemini_key(env, key_file)
        assert junk.split()[0] not in str(caught.value)


def test_a_missing_key_file_is_missing_not_an_error(tmp_path):
    with pytest.raises(GeminiKeyMissing):
        load_gemini_key({}, tmp_path / "does-not-exist")


def test_redact_removes_every_secret_and_its_url_encoded_form():
    text = f"url=https://x/?key={KEY} and {KEY} again"

    assert KEY not in redact(text, [KEY])
    assert redact(text, [KEY]).count("[redacted]") == 2
    assert redact("nothing here", [KEY, ""]) == "nothing here"


def test_the_key_never_appears_in_a_failure_even_if_the_server_message_echoes_it():
    echoing = FakeAPIError(400, "INVALID_ARGUMENT", f"bad request for key {KEY}")
    model, _, _ = make([echoing])

    with pytest.raises(ModelCallFailed) as caught:
        model.create(REQUEST)

    failure = caught.value
    assert KEY not in str(failure) and KEY not in repr(failure)
    assert KEY not in repr(failure.args) and failure.__cause__ is None
    assert failure.__suppress_context__  # no chained traceback carrying the original error


def test_the_adapter_does_not_show_the_key_when_printed():
    model, _, _ = make([response([text_part("ok")])])

    assert KEY not in repr(model) and KEY not in str(model)


# ------------------------------------------------------ the real SDK against a loopback server

try:
    from google import genai
except ImportError:  # the optional "gemini" extra is not installed
    genai = None

needs_sdk = pytest.mark.skipif(genai is None, reason="google-genai is not installed")


@pytest.fixture
def server():
    bodies, headers, replies = [], [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            headers.append(dict(self.headers))
            status, payload = replies.pop(0)
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):  # keep test output quiet
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}", bodies, headers, replies
    httpd.shutdown()


def sdk_model(url, **kwargs):
    from google.genai import types

    client = genai.Client(
        api_key=KEY,
        http_options=types.HttpOptions(
            base_url=url, retry_options=types.HttpRetryOptions(attempts=1)
        ),
    )
    sleeps = []
    model = GeminiModel(client, "gemini-test", sleep=sleeps.append, secrets=[KEY], **kwargs)
    return model, sleeps


WIRE_REPLY = {
    "candidates": [
        {
            "content": {
                "role": "model",
                "parts": [
                    {"text": "Checking."},
                    {
                        "functionCall": {"name": "delegate", "args": {"agent": "booking"}},
                        "thoughtSignature": "c2lnLWJ5dGVz",  # base64 of b"sig-bytes"
                    },
                ],
            },
            "finishReason": "STOP",
        }
    ],
    "usageMetadata": {
        "promptTokenCount": 11,
        "candidatesTokenCount": 7,
        "thoughtsTokenCount": 3,
        "cachedContentTokenCount": 2,
        "totalTokenCount": 21,
    },
}


@needs_sdk
def test_through_the_real_sdk_the_request_and_reply_are_mapped_and_signatures_round_trip(server):
    url, bodies, headers, replies = server
    replies += [(200, WIRE_REPLY), (200, {**WIRE_REPLY, "candidates": [
        {"content": {"role": "model", "parts": [{"text": "Done."}]}, "finishReason": "STOP"}
    ]})]  # fmt: skip
    model, _ = sdk_model(url)

    first = model.create(REQUEST)

    [body] = bodies
    assert body["systemInstruction"]["parts"] == [{"text": "SYSTEM"}]
    declarations = body["tools"][0]["functionDeclarations"]
    assert [d["name"] for d in declarations] == ["delegate", "list_branches"]
    assert declarations[0]["parameters_json_schema"]["required"] == ["agent"]
    assert "parameters_json_schema" not in declarations[1]
    assert body["contents"] == [{"role": "user", "parts": [{"text": "hello"}]}]
    assert first.text == "Checking."
    [use] = first.tool_uses
    assert (use.name, use.input) == ("delegate", {"agent": "booking"})
    assert first.usage == Usage(input_tokens=9, output_tokens=10, cache_read_input_tokens=2)

    history = [
        *REQUEST.messages,
        {"role": "assistant", "content": first.raw_content},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": use.id, "content": '{"result": "ok"}'}
        ]},
    ]  # fmt: skip
    second = model.create(ModelRequest("orchestrator", "SYSTEM", TOOLS, history))

    sent = bodies[1]["contents"]
    assert [c["role"] for c in sent] == ["user", "model", "user"]
    assert sent[1]["parts"][1]["thoughtSignature"] == "c2lnLWJ5dGVz"
    assert sent[1]["parts"][1]["functionCall"]["name"] == "delegate"
    response_part = sent[2]["parts"][0]["functionResponse"]
    assert response_part["name"] == "delegate" and response_part["response"] == {"result": "ok"}
    assert second.text == "Done."


@needs_sdk
def test_through_the_real_sdk_a_429_with_retry_info_is_waited_out_and_retried(server):
    url, bodies, _, replies = server
    limited = {
        "error": {
            "code": 429,
            "status": "RESOURCE_EXHAUSTED",
            "message": "You exceeded your current quota.",
            "details": [
                quota_failure("GenerateRequestsPerMinutePerProjectPerModel-FreeTier"),
                retry_info("17s"),
            ],
        }
    }
    replies += [(429, limited), (503, {"error": {"code": 503, "status": "UNAVAILABLE",
                                                  "message": "overloaded"}}),
                (200, WIRE_REPLY)]  # fmt: skip
    model, sleeps = sdk_model(url)

    reply = model.create(REQUEST)

    assert sleeps == [17.0, 2.0]  # the server's 17 s, then the backoff's second step
    assert len(bodies) == 3 and reply.attempts == 3 and reply.backoff_s == 19.0


@needs_sdk
def test_through_the_real_sdk_the_key_goes_in_a_header_and_never_in_a_failure(server):
    url, _, headers, replies = server
    replies += [(403, {"error": {"code": 403, "status": "PERMISSION_DENIED",
                                 "message": f"API key {KEY} is invalid"}})]  # fmt: skip
    model, _ = sdk_model(url)

    with pytest.raises(ModelCallFailed) as caught:
        model.create(REQUEST)

    assert headers[0].get("x-goog-api-key") == KEY  # the SDK's own header, never our output
    assert KEY not in str(caught.value) and caught.value.status == 403
