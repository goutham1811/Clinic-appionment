"""#116 item 1: a released or expired hold must not stay "pending" in the turn state."""

from assistant.executor import RunSink, ToolExecutor
from assistant.model import ScriptedModel, say
from assistant.runtime import run_turn

from .helpers import make_world
from .test_gates import AVAILABILITY


def held(backend, session):
    token = backend.get_availability(session, **AVAILABILITY)["slots"][0]["slot_token"]
    executor = ToolExecutor(backend)
    sink = RunSink()
    result = executor.call(
        "booking", session, "hold_slot", {"slot_token": token, "profile_id": "profile-1"}, sink
    )
    session.task_state.hold_id = result["hold_id"]
    return executor, sink, result["hold_id"]


def test_release_hold_clears_the_pending_action_and_the_task_state_hold():
    _, backend, session = make_world()
    executor, sink, hold_id = held(backend, session)
    assert sink.pending_action == {"type": "booking", "id": hold_id}

    executor.call("booking", session, "release_hold", {"hold_id": hold_id}, sink)

    assert sink.pending_action is None
    assert session.task_state.hold_id is None


def test_a_hold_that_expired_between_turns_is_dropped_from_the_orchestrator_context():
    clock, backend, session = make_world()
    _, _, hold_id = held(backend, session)
    clock.advance(minutes=10)
    model = ScriptedModel([say("Hello.")])

    run_turn(model=model, backend=backend, session=session, message="hi")

    assert session.task_state.hold_id is None
    first_request = model.requests[0]
    assert "hold_pending=False" in str(first_request.messages)
    assert hold_id not in str(first_request.messages)


def test_get_availability_refuses_an_unknown_or_mismatched_doctor():
    import pytest

    from assistant.stub_backend import BackendError

    _, backend, session = make_world()
    for doctor_id in ("doctor-nope", backend._doctor_id("branch-2", "cardiology")):
        with pytest.raises(BackendError) as refused:
            backend.get_availability(session, **AVAILABILITY, doctor_id=doctor_id)
        assert refused.value.code == "unknown_doctor"
    own = backend._doctor_id("branch-1", "cardiology")
    assert backend.get_availability(session, **AVAILABILITY, doctor_id=own)["slots"]
