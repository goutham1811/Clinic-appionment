"""Test helpers: a scripted model and small builders for its steps."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from assistant.clock import FakeClock
from assistant.runtime import Config, Session
from assistant.stub_backend import StubBackend

# Tuesday 2026-12-01 09:30 IST. "Saturday" in these tests is 2026-12-05.
START = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)


def make_world(*, authenticated: bool = True):
    clock = FakeClock(START)
    backend = StubBackend(clock)
    session = Session(session_id="session-a", authenticated=authenticated)
    return clock, backend, session


def last_tool_result(request) -> dict:
    """The most recent tool_result in a model request, parsed from its JSON text."""
    for message in reversed(request.messages):
        if message["role"] != "user" or isinstance(message["content"], str):
            continue
        for block in message["content"]:
            if block.get("type") == "tool_result":
                return json.loads(
                    block["content"].removeprefix("<tool_result>").removesuffix("</tool_result>")
                )
    raise AssertionError("no tool_result in request")


def tool_names(request) -> set[str]:
    return {tool["name"] for tool in request.tools}


# The FAQ Agent is live (#44). Tests that only need "a delegation happened" keep it stubbed.
FAQ_STUBBED = Config(live_agents=frozenset({"booking"}))
