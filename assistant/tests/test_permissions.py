"""The tool executor through the turn seam: allowlists, the anonymous rule, host-only actions."""

from assistant.allowlists import ALLOWLISTS
from assistant.executor import Rejection
from assistant.model import ScriptedModel, calls, say
from assistant.runtime import run_turn

from .helpers import FAQ_STUBBED, last_tool_result, make_world, tool_names
from .test_turn_booking import BOOK_SATURDAY_MORNING, booking_script


def test_booking_agent_cannot_call_a_cancellation_tool():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            calls(("request_cancel", {"appointment_id": "appt-1"})),
            calls(("submit_result", {"status": "needs_input", "question": "Which branch?"})),
            say("Which branch would you like?"),
        ]
    )

    result = run_turn(model=model, backend=backend, session=session, message="book cardiology")

    assert result.rejections == [Rejection("booking", "request_cancel", "not_allowed")]
    assert last_tool_result(model.requests[2]) == {"error": "tool_not_permitted"}
    assert result.reply == "Which branch would you like?"


def test_orchestrator_cannot_call_scheduling_tools():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            calls(("get_availability", {"branch_id": "branch-1", "service_id": "svc-ent"})),
            say("Let me get a specialist for that."),
        ]
    )

    result = run_turn(model=model, backend=backend, session=session, message="any slots?")

    assert result.rejections == [Rejection("orchestrator", "get_availability", "not_allowed")]
    assert last_tool_result(model.requests[1]) == {"error": "tool_not_permitted"}


def test_anonymous_session_cannot_reach_the_booking_agent():
    _, backend, session = make_world(authenticated=False)
    model = ScriptedModel(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            say("Please verify your phone number with the OTP first."),
        ]
    )

    result = run_turn(model=model, backend=backend, session=session, message="book a dentist")

    assert result.rejections == [Rejection("booking", "delegate", "unauthenticated")]
    assert model.remaining == 0  # the Booking Agent never ran: only two model calls were made
    assert len(model.requests) == 2
    assert result.ui == [] and result.pending_action is None


def test_anonymous_session_can_reach_the_faq_agent():
    _, backend, session = make_world(authenticated=False)
    model = ScriptedModel(
        [
            calls(("delegate", {"agent": "faq", "intent": "ask_price"})),
            say("Here is the price."),
        ]
    )

    result = run_turn(
        model=model,
        backend=backend,
        session=session,
        message="skin consult cost?",
        config=FAQ_STUBBED,
    )

    assert result.route == "faq"
    assert result.rejections == []


def test_no_agent_can_confirm_or_discard():
    host_only = ("confirm_booking", "confirm_cancel", "confirm_reschedule", "discard")
    for agent, allowed in ALLOWLISTS.items():
        assert not allowed & set(host_only), agent

    _, backend, session = make_world()
    model = ScriptedModel(booking_script())
    run_turn(model=model, backend=backend, session=session, message="cardiologist Saturday")
    for request in model.requests:
        assert not any(name.startswith(("confirm", "discard")) for name in tool_names(request))


def test_each_agent_is_only_shown_its_own_tools():
    _, backend, session = make_world()
    model = ScriptedModel(booking_script())
    run_turn(model=model, backend=backend, session=session, message="cardiologist Saturday")

    orchestrator, booking = model.requests[0], model.requests[1]
    assert tool_names(orchestrator) == {"delegate", "create_handoff"}
    assert tool_names(booking) == ALLOWLISTS["booking"] | {"submit_result"}
