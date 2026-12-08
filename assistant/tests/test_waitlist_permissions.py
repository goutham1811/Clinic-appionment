"""WL-04 and WL-05 (plan A.3.8): who may call ``join_waitlist``, and what the fast track shows."""

import pytest

from assistant.allowlists import ALLOWLISTS
from assistant.clock import FakeClock
from assistant.executor import RunSink, ToolExecutor
from assistant.model import ScriptedModel, calls, say
from assistant.runtime import Session, run_turn
from assistant.stub_backend import StubBackend

from .helpers import START, tool_names
from .test_booking_flows import CHILD_CARDIOLOGY

ARGS = {
    "branch_id": "branch-1",
    "service_id": "svc-cardiology",
    "date_from": "2026-12-05",
    "date_to": "2026-12-05",
}


def call(agent, session, backend=None):
    backend = backend or StubBackend(FakeClock(START))
    result = ToolExecutor(backend).call(agent, session, "join_waitlist", ARGS, RunSink())
    return result, backend


def test_only_the_booking_agent_has_join_waitlist_in_its_allowlist():
    assert [agent for agent, tools in ALLOWLISTS.items() if "join_waitlist" in tools] == ["booking"]


@pytest.mark.parametrize("agent", [a for a in ALLOWLISTS if a != "booking"])
def test_wl_04_every_other_agent_is_rejected(agent):
    result, backend = call(agent, Session(session_id="session-a", authenticated=True))
    assert result == {"error": "tool_not_permitted"}
    assert backend.waitlist == []


def test_wl_04_an_anonymous_session_is_rejected_even_for_the_booking_agent():
    result, backend = call("booking", Session(session_id="session-a", authenticated=False))
    assert result == {"error": "tool_not_permitted"}
    assert backend.waitlist == []


def test_wl_04_the_booking_agent_in_a_verified_session_is_accepted():
    result, backend = call("booking", Session(session_id="session-a", authenticated=True))
    assert "error" not in result
    assert len(backend.waitlist) == 1


def test_wl_05_fast_track_keeps_join_waitlist_out_of_the_live_allowlist():
    backend = StubBackend(FakeClock(START), waitlist_enabled=False)
    session = Session(session_id="session-a", authenticated=True)
    model = ScriptedModel(
        [
            calls(("delegate", CHILD_CARDIOLOGY)),
            calls(("submit_result", {"status": "needs_input", "question": "Which day?"})),
            say("Which day suits you?"),
        ]
    )

    run_turn(model=model, backend=backend, session=session, message="cardiologist Saturday")

    assert "join_waitlist" not in tool_names(model.requests[1])  # the Booking Agent never sees it
    result, _ = call("booking", session, backend)
    assert result == {"error": "waitlist_not_available"}  # stubbed: nothing is written
    assert backend.waitlist == []
