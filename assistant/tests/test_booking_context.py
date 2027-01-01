"""What the Booking Agent is told each turn.

The branch picked above the chat is in effect unless the patient names another in chat; the
orchestrator and specialists get the branch in effect and a fourteen-day date and weekday list;
the service and branch ids stay with the task across turns; a specialist error is answered by
the server; the no-cover message from the server is never dropped. The model is scripted and the
stub backend is the source of truth.
"""

from assistant.model import ScriptedModel, calls, say
from assistant.runtime import run_turn

from .helpers import make_world

# 2026-12-01 is a Tuesday (helpers.START is 09:30 IST that day). Fourteen days run to 12-14.
CHILD_CARDIOLOGY = {"agent": "booking", "intent": "book_appointment"}
CARDIOLOGY = {"specialty": "Cardiology", "profile": "child"}
SUBMIT_DONE = calls(("submit_result", {"status": "done", "facts": ["ok"]}))
NO_CARDIOLOGY_AT_HOUR = "Cardiology has no doctors at that hour."


def delegate_booking(**entities):
    return calls(("delegate", CHILD_CARDIOLOGY | {"entities": CARDIOLOGY | entities}))


def test_the_orchestrator_is_given_the_branch_picked_above_the_chat_and_fourteen_days():
    _, backend, session = make_world()
    model = ScriptedModel([say("Hello.")])

    run_turn(
        model=model, backend=backend, session=session, message="hi", selected_branch="branch-2"
    )

    context = model.requests[0].messages[0]["content"]
    assert "branch in effect: branch-2 (Hillcrest Branch)" in context
    assert "branch-1 (Riverside Branch)" in context  # every branch, so a name can be mapped
    assert "2026-12-01 Tuesday" in context and "2026-12-14 Monday" in context
    assert "2026-12-15" not in context


def test_the_branch_picked_above_the_chat_is_not_asked_for_again():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            delegate_booking(),
            calls(
                (
                    "get_availability",
                    {
                        "branch_id": "branch-2",
                        "service_id": "svc-cardiology",
                        "date_from": "2026-12-05",
                        "date_to": "2026-12-05",
                    },
                )
            ),
            SUBMIT_DONE,
            say("Here are the times."),
        ]
    )

    result = run_turn(
        model=model,
        backend=backend,
        session=session,
        message="a cardiologist",
        selected_branch="branch-2",
    )

    assert result.outcomes == [("booking", "done")]
    assert "Which branch" not in result.reply
    booking_context = model.requests[1].messages[0]["content"]
    assert "branch in effect: branch-2 (Hillcrest Branch)" in booking_context
    assert "2026-12-14 Monday" in booking_context


def test_a_branch_named_in_chat_overrides_the_branch_picked_above_it():
    _, backend, session = make_world()
    model = ScriptedModel([delegate_booking(branch="Riverside"), SUBMIT_DONE, say("Done.")])

    run_turn(
        model=model, backend=backend, session=session, message="riverside, a cardiologist",
        selected_branch="branch-2",
    )  # fmt: skip

    booking_context = model.requests[1].messages[0]["content"]
    assert "branch in effect: branch-1 (Riverside Branch)" in booking_context
    assert "branch in effect: branch-2" not in booking_context


# Issue: the Branch box kept the old branch after the patient named another in chat, so the
# phone numbers shown came from the wrong branch. The turn reports the branch in effect.
def test_the_turn_reports_the_branch_named_in_chat_as_the_one_in_effect():
    _, backend, session = make_world()
    model = ScriptedModel([delegate_booking(branch="Riverside"), SUBMIT_DONE, say("Done.")])

    result = run_turn(
        model=model, backend=backend, session=session, message="riverside, a cardiologist",
        selected_branch="branch-2",
    )  # fmt: skip

    assert result.branch_id == "branch-1"


def test_a_branch_picked_in_the_box_after_one_named_in_chat_replaces_it():
    _, backend, session = make_world()
    first = ScriptedModel([delegate_booking(branch="Riverside"), SUBMIT_DONE, say("Done.")])
    run_turn(model=first, backend=backend, session=session, message="riverside, a cardiologist",
             selected_branch="branch-2")  # fmt: skip

    # The box followed to Riverside, then the patient picked Hillcrest in it.
    second = ScriptedModel([delegate_booking(), SUBMIT_DONE, say("Done.")])
    result = run_turn(model=second, backend=backend, session=session, message="the 6th",
                      selected_branch="branch-2")  # fmt: skip

    booking_context = second.requests[1].messages[0]["content"]
    assert "branch in effect: branch-2 (Hillcrest Branch)" in booking_context
    assert result.branch_id == "branch-2"


def test_a_branch_named_in_chat_stays_in_effect_once_the_box_has_followed_it():
    _, backend, session = make_world()
    first = ScriptedModel([delegate_booking(branch="Riverside"), SUBMIT_DONE, say("Done.")])
    run_turn(model=first, backend=backend, session=session, message="riverside, a cardiologist",
             selected_branch="branch-2")  # fmt: skip

    second = ScriptedModel([delegate_booking(), SUBMIT_DONE, say("Done.")])
    result = run_turn(model=second, backend=backend, session=session, message="the 6th",
                      selected_branch="branch-1")  # fmt: skip

    assert result.branch_id == "branch-1"


def test_a_signed_out_patient_who_names_a_branch_to_book_has_it_reported():
    _, backend, session = make_world(authenticated=False)
    model = ScriptedModel([delegate_booking(branch="Riverside"), say("Please verify.")])

    result = run_turn(
        model=model, backend=backend, session=session, message="riverside, a cardiologist",
        selected_branch="branch-2",
    )  # fmt: skip

    assert result.branch_id == "branch-1"


def test_a_specialist_error_is_answered_with_the_server_could_not_check_reply():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            delegate_booking(),
            say("Riverside has no slots on 1 January."),  # no tool, so the agent is nudged
            say("Still no tool call."),  # the nudged agent still gives no result: an error
            say("There are no slots on 1 January, so try another day."),
        ]
    )

    result = run_turn(
        model=model, backend=backend, session=session, message="a cardiologist",
        selected_branch="branch-1",
    )  # fmt: skip

    assert result.outcomes == [("booking", "error")]
    assert result.reply.startswith("I could not check")
    assert "no slots" not in result.reply.lower()


def test_the_service_and_branch_ids_are_kept_for_the_next_turn():
    _, backend, session = make_world()
    first = ScriptedModel(
        [
            delegate_booking(),
            calls(
                (
                    "get_availability",
                    {
                        "branch_id": "branch-1",
                        "service_id": "svc-cardiology",
                        "date_from": "2026-12-05",
                        "date_to": "2026-12-05",
                    },
                )
            ),
            SUBMIT_DONE,
            say("Here are the times."),
        ]
    )
    run_turn(model=first, backend=backend, session=session, message="a cardiologist",
             selected_branch="branch-1")  # fmt: skip

    second = ScriptedModel([delegate_booking(date_from="2026-12-06"), SUBMIT_DONE, say("Done.")])
    run_turn(model=second, backend=backend, session=session, message="the 6th",
             selected_branch="branch-1")  # fmt: skip

    booking_context = second.requests[1].messages[0]["content"]
    assert "known ids: service_id=svc-cardiology; branch_id=branch-1" in booking_context


def test_the_no_cover_message_from_the_server_is_not_dropped_by_the_model():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            delegate_booking(time_of_day="night"),
            calls(
                (
                    "get_availability",
                    {
                        "branch_id": "branch-1",
                        "service_id": "svc-cardiology",
                        "date_from": "2026-12-05",
                        "date_to": "2026-12-05",
                        "time_of_day": "night",
                    },
                )
            ),
            calls(("submit_result", {"status": "done", "facts": ["no cover at night"]})),
            say("Nothing is open that night. Would a daytime slot work?"),
        ]
    )

    result = run_turn(model=model, backend=backend, session=session, message="at 3 AM",
                      selected_branch="branch-1")  # fmt: skip

    assert NO_CARDIOLOGY_AT_HOUR in result.reply


def test_the_stub_search_finds_neurology_for_a_neurologist():
    _, backend, session = make_world()

    found = backend.search_services(session, "neurologist")["services"]

    assert [s["specialty"] for s in found] == ["Neurology"]
