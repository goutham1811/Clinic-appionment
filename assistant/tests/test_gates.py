"""Server-issued tokens and the pending-action limit (plan 8.5 gates 1, 4 and 17)."""

from assistant.executor import RunSink, ToolExecutor
from assistant.model import ScriptedModel, calls, say
from assistant.runtime import Session, run_turn

from .helpers import last_tool_result, make_world
from .test_turn_booking import BOOK_SATURDAY_MORNING

AVAILABILITY = {
    "branch_id": "branch-1",
    "service_id": "svc-cardiology",
    "date_from": "2026-12-05",
    "date_to": "2026-12-05",
}


def hold_turn(backend, session, token_step, *, extra_steps=()):
    """A turn where the Booking Agent tries ``hold_slot`` with the token ``token_step`` gives."""
    model = ScriptedModel(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            *extra_steps,
            token_step,
            calls(("submit_result", {"status": "done", "facts": ["held"]})),
            say("Done."),
        ]
    )
    result = run_turn(model=model, backend=backend, session=session, message="the first one")
    return model, result


def hold_with(token):
    return calls(("hold_slot", {"slot_token": token, "profile_id": "profile-1"}))


def test_a_made_up_slot_token_is_refused():
    _, backend, session = make_world()

    model, result = hold_turn(backend, session, hold_with("slot-999"))

    assert last_tool_result(model.requests[2]) == {"error": "unknown_slot_token"}
    assert result.pending_action is None


def test_a_token_issued_to_another_session_is_refused():
    _, backend, session = make_world()
    other = Session(session_id="session-b", authenticated=True, account_id="account-b")
    token = backend.get_availability(other, **AVAILABILITY)["slots"][0]["slot_token"]

    model, result = hold_turn(backend, session, hold_with(token))

    assert last_tool_result(model.requests[2]) == {"error": "unknown_slot_token"}
    assert result.pending_action is None


def test_an_expired_slot_token_is_refused():
    clock, backend, session = make_world()
    token = backend.get_availability(session, **AVAILABILITY)["slots"][0]["slot_token"]
    clock.advance(minutes=11)  # slot tokens live 10 minutes (plan 7)

    model, result = hold_turn(backend, session, hold_with(token))

    assert last_tool_result(model.requests[2]) == {"error": "slot_token_expired"}
    assert result.pending_action is None


def test_holding_an_offered_slot_stages_a_booking_the_patient_must_still_confirm():
    _, backend, session = make_world()
    token = backend.get_availability(session, **AVAILABILITY)["slots"][0]["slot_token"]

    def present(request):
        hold_id = last_tool_result(request)["hold_id"]
        return calls(("present_appointment", {"hold_id": hold_id}))

    model = ScriptedModel(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            hold_with(token),
            present,
            calls(("submit_result", {"status": "done", "facts": ["Held for the patient."]})),
            say("I am holding that time. Press Confirm to book it."),
        ]
    )
    result = run_turn(model=model, backend=backend, session=session, message="the first one")

    assert result.pending_action == {"type": "booking", "id": "hold-1"}
    [card] = result.ui
    assert card["type"] == "appointment" and card["actions"] == ["confirm", "discard"]
    assert card["doctor_name"] == "Dr. Nair" and "IST" in card["local_label"]
    assert not {"patient", "patient_name", "name", "phone"} & set(card)  # no identity (plan 8.4)
    assert session.task_state.hold_id == "hold-1"


def test_a_second_hold_for_the_same_account_is_refused():
    """GAT-04 at the backend: the delegation gate (GAT-10) is not the only line of defence."""
    _, backend, session = make_world()
    first, second = (
        backend.get_availability(session, **AVAILABILITY)["slots"][i]["slot_token"] for i in (0, 1)
    )
    backend.hold_slot(session, first, "profile-1")

    outcome = ToolExecutor(backend).call(
        "booking",
        session,
        "hold_slot",
        {"slot_token": second, "profile_id": "profile-1"},
        RunSink(),
    )

    assert outcome == {"error": "pending_action_exists"}


def test_a_model_cannot_name_the_patient_in_a_tool_call():
    _, backend, session = make_world()
    token = backend.get_availability(session, **AVAILABILITY)["slots"][0]["slot_token"]
    sneaky = calls(
        ("hold_slot", {"slot_token": token, "profile_id": "profile-1", "account_id": "account-b"})
    )

    model, result = hold_turn(backend, session, sneaky)

    assert last_tool_result(model.requests[2]) == {"error": "invalid_arguments"}
    assert result.pending_action is None


def test_get_availability_refuses_an_unknown_or_mismatched_doctor():
    import pytest

    from assistant.stub_backend import BackendError

    _, backend, session = make_world()
    wrong = (
        "doctor-nope",
        "",
        backend._doctor_id("branch-2", "cardiology"),  # another branch's cardiologist
        backend._doctor_id("branch-1", "dentistry"),  # the same branch, the wrong specialty
    )
    for doctor_id in wrong:
        with pytest.raises(BackendError) as refused:
            backend.get_availability(session, **AVAILABILITY, doctor_id=doctor_id)
        assert refused.value.code == "unknown_doctor"
    own = backend._doctor_id("branch-1", "cardiology")
    assert backend.get_availability(session, **AVAILABILITY, doctor_id=own)["slots"]
