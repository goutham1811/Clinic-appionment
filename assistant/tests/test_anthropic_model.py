"""The real adapter, checked through the real SDK against a loopback server (no network).

This proves the request we send and the way we read the reply. Whether the model routes well
is what the spike run measures.
"""

import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer

import anthropic
import pytest

from assistant.model import AnthropicModel, ModelRequest, ToolUse, Usage

REPLY = {
    "id": "msg_test",
    "type": "message",
    "role": "assistant",
    "model": "claude-sonnet-5-5",
    "content": [
        {"type": "text", "text": "Checking."},
        {
            "type": "tool_use",
            "id": "toolu_1",
            "name": "delegate",
            "input": {"agent": "booking", "intent": "book_appointment"},
        },
    ],  # fmt: skip
    "stop_reason": "tool_use",
    "stop_sequence": None,
    "usage": {
        "input_tokens": 11,
        "output_tokens": 7,
        "cache_read_input_tokens": 3,
        "cache_creation_input_tokens": 2,
    },
}


@pytest.fixture
def server():
    bodies: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            bodies.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            payload = json.dumps(REPLY).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):  # keep test output quiet
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}", bodies
    httpd.shutdown()


def make_model(url: str, thinking):
    client = anthropic.Anthropic(api_key="test-key-not-real", base_url=url, max_retries=0)
    return AnthropicModel(client, "claude-sonnet-5-5", thinking)


REQUEST = ModelRequest(
    role="orchestrator",
    system="SYSTEM",
    tools=[
        {"name": "delegate", "description": "d", "input_schema": {"type": "object"}},
        {"name": "lookup", "description": "l", "input_schema": {"type": "object"}},
    ],
    messages=[{"role": "user", "content": "hello"}],
    max_tokens=321,
)


def test_the_adapter_sends_the_request_and_reads_text_tool_calls_and_usage(server):
    url, bodies = server

    reply = make_model(url, {"type": "between_tools"}).create(REQUEST)

    [body] = bodies
    assert body["model"] == "claude-sonnet-5-5" and body["max_tokens"] == 321
    assert body["system"] == [
        {"type": "text", "text": "SYSTEM", "cache_control": {"type": "ephemeral"}}
    ]
    assert body["tools"][:-1] == REQUEST.tools[:-1]
    assert body["tools"][-1] == {**REQUEST.tools[-1], "cache_control": {"type": "ephemeral"}}
    assert "cache_control" not in REQUEST.tools[-1]  # the caller's request is not changed
    assert body["thinking"] == {"type": "between_tools"}
    assert reply.text == "Checking."
    assert reply.tool_uses == [
        ToolUse("toolu_1", "delegate", {"agent": "booking", "intent": "book_appointment"})
    ]
    assert reply.stop_reason == "tool_use"
    assert reply.usage == Usage(11, 7, 3, 2) and reply.usage.total == 23
    assert reply.latency_s > 0


def test_the_assistant_turn_is_passed_back_to_the_api_unchanged(server):
    url, bodies = server
    model = make_model(url, None)
    first = model.create(REQUEST)

    history = [
        *REQUEST.messages,
        {"role": "assistant", "content": first.raw_content},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_1",
                                      "content": "{}"}]},
    ]  # fmt: skip
    model.create(ModelRequest("orchestrator", "SYSTEM", REQUEST.tools, history))

    assert "thinking" not in bodies[1]  # --thinking off sends no thinking field
    assistant_turn = bodies[1]["messages"][1]["content"]
    assert [block["type"] for block in assistant_turn] == ["text", "tool_use"]
    assert assistant_turn[1]["id"] == "toolu_1"


def test_only_the_last_of_several_tools_is_marked_for_caching(server):
    url, bodies = server

    make_model(url, None).create(REQUEST)

    [body] = bodies
    assert [t["name"] for t in body["tools"]] == ["delegate", "lookup"]
    assert "cache_control" not in body["tools"][0]
    assert body["tools"][1]["cache_control"] == {"type": "ephemeral"}
    assert all("cache_control" not in tool for tool in REQUEST.tools)


def test_a_request_with_no_tools_sends_none_to_cache(server):
    url, bodies = server

    make_model(url, None).create(replace(REQUEST, tools=[]))

    [body] = bodies
    assert not body.get("tools")
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
