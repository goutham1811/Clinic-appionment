"""The tool executor: argument errors and unexpected handler failures."""

import logging

import pytest

from assistant.executor import RunSink, ToolExecutor

from .helpers import make_world


def call(executor, session, tool, args, agent="booking"):
    return executor.call(agent, session, tool, args, RunSink())


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("hold_slot", {"slot_token": "t", "profile_id": "p", "account_id": "other"}),
        ("hold_slot", {"profile_id": "p"}),
        ("present_slots", {"slot_tokens": "slot-1"}),
    ],
)
def test_bad_arguments_are_reported_as_invalid_arguments(tool, args):
    _, backend, session = make_world()

    assert call(ToolExecutor(backend), session, tool, args) == {"error": "invalid_arguments"}


def test_an_unexpected_handler_failure_is_a_generic_error_logged_by_type_only(caplog):
    _, backend, session = make_world()
    executor = ToolExecutor(backend)

    def broken(session, args, sink):
        raise TypeError("secret health detail")

    executor.register("list_branches", broken)

    with caplog.at_level(logging.ERROR, logger="assistant.executor"):
        result = call(executor, session, "list_branches", {})

    assert result == {"error": "tool_failed"}
    assert "TypeError" in caplog.text
    assert "secret health detail" not in caplog.text
