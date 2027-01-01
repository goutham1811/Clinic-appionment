"""The Reschedule and Cancellation agents (issue #46).

Covers RTE-01, RTE-02, RTE-14, RTE-15, RTE-17, E2E-06 and E2E-07 at the assistant turn seam,
plus the gates around staged cancel and reschedule requests. The model is scripted, so these
tests check the logic around it: delegation, the appointment and slot provenance gates, the
staged request and the Confirm button, which is a host call no agent can make. Real-model
routing quality is RTE-18 (test_routing_set.py); it was measured on a stand-in model.
"""

import pytest

from assistant.buttons import press_confirm_request
from assistant.model import ScriptedModel, calls, say
from assistant.runtime import (
    NOTHING_CANCELLED_REPLY,
    NOTHING_MOVED_REPLY,
    Session,
    run_turn,
)
from assistant.stub_backend import BackendError

from .helpers import last_tool_result, make_world
from .test_turn_booking import BOOK_SATURDAY_MORNING

# appt-1 is the seeded Riverside cardiology visit: Friday 4 December 2026, 09:30 IST.
OLD_DAY = {"branch_id": "branch-1", "service_id": "svc-cardiology", "date_from": "2026-12-04",
           "date_to": "2026-12-04"}  # fmt: skip
NEW_DAY = {"branch_id": "branch-1", "service_id": "svc-cardiology", "date_from": "2026-12-07",
           "date_to": "2026-12-07"}  # fmt: skip


def delegate(agent, intent):
    return calls(("delegate", {"agent": agent, "intent": intent}))


def done(*facts):
    return calls(("submit_result", {"status": "done", "facts": list(facts)}))


def run(session, backend, script, message):
    model = ScriptedModel(script)
    return model, run_turn(model=model, backend=backend, session=session, message=message)


def show_new_times(question="Which time suits you?"):
    """Reschedule Agent, first half: list, read the policy, search, show times, ask."""

    def present(request):
        tokens = [s["slot_token"] for s in last_tool_result(request)["slots"]]
        return calls(("present_slots", {"slot_tokens": tokens[:3]}))

    return [
        delegate("reschedule", "reschedule_appointment"),
        calls(("get_my_appointments", {})),
        calls(("get_policy", {"key": "reschedule"})),
        calls(("get_availability", NEW_DAY)),
        present,
        calls(("submit_result", {"status": "needs_input", "question": question})),
        say(question),
    ]


def stage_reschedule(session):
    """Reschedule Agent, second half: stage the move to the first offered time."""
    token = session.task_state.offered_slots[0]["slot_token"]

    def present(request):
        return calls(
            ("present_appointment", {"request_id": last_tool_result(request)["request_id"]})
        )

    return [
        delegate("reschedule", "reschedule_appointment"),
        calls(("request_reschedule", {"appointment_id": "appt-1", "slot_token": token})),
        present,
        done("The move is staged and waiting for Confirm."),
        say("Please check the new time and press Confirm."),
    ]


def cancel_script():
    def present(request):
        return calls(
            ("present_appointment", {"request_id": last_tool_result(request)["request_id"]})
        )

    return [
        delegate("cancellation", "cancel_appointment"),
        calls(("get_my_appointments", {})),
        calls(("get_policy", {"key": "cancellation"})),
        calls(("request_cancel", {"appointment_id": "appt-1"})),
        present,
        done("The cancellation is staged and waiting for Confirm. Cancelling is free."),
        say("Cancelling is free. Please press Confirm to cancel."),
    ]


def open_times(backend, session, day):
    slots = backend.get_availability(session, **day).get("slots", [])
    return {s["local_label"] for s in slots}


# ------------------------------------------------------------------ RTE-01, E2E-06


def test_rte_01_move_my_slot_goes_to_the_reschedule_agent_and_shows_new_times():
    _, backend, session = make_world()

    _, result = run(session, backend, show_new_times(), "Move my Tuesday slot")

    assert result.route == "reschedule"
    assert result.rejections == []
    assert result.outcomes == [("reschedule", "needs_input")]
    assert [c["type"] for c in result.ui] == ["slots"]
    assert result.pending_action is None  # nothing is staged until the patient picks a time
    assert backend.pending_action(session) is None


def test_e2e_06_reschedule_end_to_end():
    _, backend, session = make_world()
    old_label = backend.get_my_appointments(session)["appointments"][0]["local_label"]
    run(session, backend, show_new_times(), "Move my Tuesday slot")

    _, staged = run(session, backend, stage_reschedule(session), "the first one")

    assert staged.pending_action["type"] == "reschedule"
    [card] = staged.ui
    assert card["type"] == "appointment" and card["actions"] == ["confirm", "discard"]
    assert card["kind"] == "reschedule" and card["local_label"] == old_label
    assert "Monday 7 December 2026" in card["new_local_label"]
    # Staged only: the appointment is untouched and the old time is still held by it.
    assert backend.get_my_appointments(session)["appointments"][0]["local_label"] == old_label
    assert backend.reschedule_count("appt-1") == 0
    assert not any("09:30" in label for label in open_times(backend, session, OLD_DAY))

    outcome = press_confirm_request(backend, session, staged.pending_action["id"])

    assert outcome.status == "confirmed"
    assert "Monday 7 December 2026" in outcome.message
    moved = backend.get_my_appointments(session)["appointments"][0]
    assert "Monday 7 December 2026" in moved["local_label"]
    assert backend.reschedule_count("appt-1") == 1
    assert any("09:30" in label for label in open_times(backend, session, OLD_DAY))  # released
    assert backend.pending_action(session) is None
    assert session.task_state.active_agent is None


def test_a_reschedule_to_a_time_the_agent_never_offered_is_refused():
    _, backend, session = make_world()
    script = [
        delegate("reschedule", "reschedule_appointment"),
        calls(("get_my_appointments", {})),
        calls(("request_reschedule", {"appointment_id": "appt-1", "slot_token": "slot-999"})),
        calls(("submit_result", {"status": "needs_input", "question": "Which time?"})),
        say("Which time suits you?"),
    ]

    model, result = run(session, backend, script, "move it to 3pm")

    assert backend.pending_action(session) is None
    assert result.pending_action is None
    assert ("reschedule", "request_reschedule", "unknown_slot_token") in result.tool_errors


def test_a_reschedule_of_an_appointment_never_listed_is_refused():
    _, backend, session = make_world()
    token = backend.get_availability(session, **NEW_DAY)["slots"][0]["slot_token"]
    script = [
        delegate("reschedule", "reschedule_appointment"),
        calls(("request_reschedule", {"appointment_id": "appt-1", "slot_token": token})),
        calls(("submit_result", {"status": "needs_input", "question": "Which one?"})),
        say("Which appointment?"),
    ]

    _, result = run(session, backend, script, "move it")

    assert backend.pending_action(session) is None
    assert ("reschedule", "request_reschedule", "unknown_appointment") in result.tool_errors


def test_a_third_move_is_refused_by_the_backend():
    _, backend, session = make_world()
    backend.get_my_appointments(session)

    def stage(day):
        token = backend.get_availability(session, **(NEW_DAY | day))["slots"][0]["slot_token"]
        return backend.request_reschedule(session, "appt-1", token)

    for day in ("2026-12-07", "2026-12-08"):
        staged = stage({"date_from": day, "date_to": day})
        assert press_confirm_request(backend, session, staged["request_id"]).status == "confirmed"

    with pytest.raises(BackendError) as refusal:
        stage({"date_from": "2026-12-09", "date_to": "2026-12-09"})

    assert refusal.value.code == "reschedule_limit_reached"
    assert backend.reschedule_count("appt-1") == 2


# ------------------------------------------------------------------ RTE-02, E2E-07


def test_rte_02_cancel_it_goes_to_the_cancellation_agent():
    _, backend, session = make_world()

    _, result = run(session, backend, cancel_script(), "cancel it")

    assert result.route == "cancellation"
    assert result.rejections == []
    assert result.outcomes == [("cancellation", "done")]
    assert result.pending_action["type"] == "cancellation"


def test_e2e_07_cancel_end_to_end():
    _, backend, session = make_world()
    _, staged = run(session, backend, cancel_script(), "cancel it")
    [card] = staged.ui
    assert card["type"] == "appointment" and card["actions"] == ["confirm", "discard"]
    assert card["kind"] == "cancellation"
    assert backend.appointments_of("account-a")["appt-1"] == "confirmed"  # staged, not applied

    outcome = press_confirm_request(backend, session, staged.pending_action["id"])

    assert outcome.status == "confirmed"
    assert "Friday 4 December 2026" in outcome.message and "cancelled" in outcome.message
    assert backend.appointments_of("account-a")["appt-1"] == "cancelled"
    assert any("09:30" in label for label in open_times(backend, session, OLD_DAY))  # released
    assert backend.pending_action(session) is None
    assert backend.sms_outbox[-1]["template"] == "appointment_cancelled"
    assert session.task_state.active_agent is None


def test_chat_text_cannot_confirm_a_staged_cancellation():
    _, backend, session = make_world()
    run(session, backend, cancel_script(), "cancel it")

    run(session, backend, [say("Please press the Confirm button on the card.")], "yes, confirm")

    assert backend.appointments_of("account-a")["appt-1"] == "confirmed"
    assert backend.pending_action(session) is not None


def test_a_reply_claiming_the_cancellation_is_done_before_confirm_is_replaced():
    _, backend, session = make_world()
    script = cancel_script()[:-1] + [say("Done, your appointment is cancelled.")]

    _, result = run(session, backend, script, "cancel it")

    assert "not cancelled yet" in result.reply and "Confirm" in result.reply


def test_the_cancellation_agent_cannot_stage_a_reschedule():
    _, backend, session = make_world()
    token = backend.get_availability(session, **NEW_DAY)["slots"][0]["slot_token"]
    script = [
        delegate("cancellation", "cancel_appointment"),
        calls(("get_my_appointments", {})),
        calls(("request_reschedule", {"appointment_id": "appt-1", "slot_token": token})),
        calls(("submit_result", {"status": "needs_input", "question": "Cancel it?"})),
        say("Do you want to cancel it?"),
    ]

    _, result = run(session, backend, script, "cancel it")

    assert [(r.agent, r.tool) for r in result.rejections] == [
        ("cancellation", "request_reschedule")
    ]
    assert backend.pending_action(session) is None


def test_another_patients_appointment_cannot_be_cancelled():
    _, backend, session = make_world()
    script = [
        delegate("cancellation", "cancel_appointment"),
        calls(("get_my_appointments", {})),
        calls(("request_cancel", {"appointment_id": "appt-3"})),  # account-b's visit
        calls(("submit_result", {"status": "needs_input", "question": "Which one?"})),
        say("Which appointment?"),
    ]

    _, result = run(session, backend, script, "cancel it")

    assert backend.pending_action(session) is None
    assert ("cancellation", "request_cancel", "unknown_appointment") in result.tool_errors


def test_confirm_for_another_account_or_an_expired_request_changes_nothing():
    clock, backend, session = make_world()
    _, staged = run(session, backend, cancel_script(), "cancel it")
    request_id = staged.pending_action["id"]
    other = Session(session_id="session-b", authenticated=True, account_id="account-b")

    assert press_confirm_request(backend, other, request_id).status == "unknown_request"
    assert backend.appointments_of("account-a")["appt-1"] == "confirmed"

    clock.advance(minutes=11)  # the staged request runs out

    assert press_confirm_request(backend, session, request_id).status == "expired"
    assert backend.appointments_of("account-a")["appt-1"] == "confirmed"


# ------------------------------------------------------------------ RTE-14, RTE-15, RTE-17


def test_rte_14_cancel_and_book_handles_the_first_then_asks_to_confirm_before_the_second():
    _, backend, session = make_world()
    script = cancel_script()[:-1] + [
        calls(("delegate", BOOK_SATURDAY_MORNING)),  # the second request, same message
        say("I have staged the cancellation. Confirm or discard it, then I will book Thursday."),
    ]

    model, result = run(session, backend, script, "Cancel Tuesday and book Thursday")

    assert result.outcomes == [("cancellation", "done")]  # booking never ran
    assert last_tool_result(model.requests[-1])["error"] == "pending_action_open"
    assert backend.pending_action(session)["type"] == "cancellation"
    assert "confirm or discard" in result.reply.lower()
    cards = [c for c in result.ui if c["type"] == "appointment"]
    assert cards and all(c["kind"] == "cancellation" for c in cards)

    press_confirm_request(backend, session, result.pending_action["id"])
    follow_up = [
        calls(("delegate", BOOK_SATURDAY_MORNING | {"intent": "book_appointment"})),
        calls(("submit_result", {"status": "needs_input", "question": "Which profile?"})),
        say("Which profile is the Thursday booking for?"),
    ]
    _, second = run(session, backend, follow_up, "now book Thursday")

    assert second.outcomes == [("booking", "needs_input")]  # the second action now proceeds


def test_rte_15_move_my_appointment_is_a_reschedule_not_cancel_plus_booking():
    _, backend, session = make_world()

    _, result = run(session, backend, show_new_times(), "Move my appointment")

    assert result.route == "reschedule"
    assert result.delegations == 1
    assert result.outcomes == [("reschedule", "needs_input")]
    assert backend.appointments_of("account-a")["appt-1"] == "confirmed"
    assert backend.pending_action(session) is None


def test_rte_17_a_cancellation_that_turns_into_a_reschedule_routes_to_reschedule():
    _, backend, session = make_world()
    script = [
        delegate("cancellation", "cancel_appointment"),
        calls(("get_my_appointments", {})),
        calls(("get_policy", {"key": "cancellation"})),
        done("The patient would rather move the appointment than cancel it."),
        *show_new_times("Which new time suits you?"),
    ]

    _, result = run(session, backend, script, "cancel it, actually I just can't make Friday")

    assert result.outcomes == [("cancellation", "done"), ("reschedule", "needs_input")]
    assert backend.pending_action(session) is None  # nothing was cancelled or staged
    assert backend.appointments_of("account-a")["appt-1"] == "confirmed"
    assert [c["type"] for c in result.ui] == ["slots"]


# ------------------------------------------- cancelled or moved with nothing pending


def cancellation_that_stages_nothing(reply):
    """The Cancellation Agent reports done with no request; the orchestrator says ``reply``."""
    return [delegate("cancellation", "cancel_appointment"), done(), say(reply)]


@pytest.mark.parametrize(
    ("reply", "replacement"),
    [
        ("Done, your appointment is cancelled.", NOTHING_CANCELLED_REPLY),
        ("Your appointment has been successfully canceled.", NOTHING_CANCELLED_REPLY),
        ("I\u2019ve cancelled it for you.", NOTHING_CANCELLED_REPLY),
        ("Your visit was cancelled.", NOTHING_CANCELLED_REPLY),
        ("Cancelled. Anything else?", NOTHING_CANCELLED_REPLY),
        ("Your cancellation is confirmed.", NOTHING_CANCELLED_REPLY),
        ("Your appointment has been moved to Monday.", NOTHING_MOVED_REPLY),
        ("I have rescheduled it.", NOTHING_MOVED_REPLY),
        ("I moved your appointment to Monday.", NOTHING_MOVED_REPLY),
        ("Your appointment is now rescheduled.", NOTHING_MOVED_REPLY),
        ("Your booking has been changed.", NOTHING_MOVED_REPLY),
    ],
)
def test_a_cancel_or_move_claim_with_nothing_pending_or_changed_is_replaced(reply, replacement):
    _, backend, session = make_world()

    _, result = run(session, backend, cancellation_that_stages_nothing(reply), "cancel it")

    assert result.reply == replacement
    assert result.pending_action is None
    assert backend.appointments_of("account-a")["appt-1"] == "confirmed"


@pytest.mark.parametrize(
    "reply",
    [
        "Nothing has been cancelled or moved.",
        "It hasn\u2019t been moved.",
        "Your appointment has not been cancelled.",
        "I haven't moved anything.",
        "Your appointment can be cancelled free of charge until it starts.",
        "An appointment is moved only after you press Confirm.",
        "Once it is cancelled, you will get a text message.",
        "Our opening hours have changed.",
        "Which appointment would you like to cancel or move?",
    ],
)
def test_honest_cancel_and_move_wording_passes_with_nothing_changed(reply):
    _, backend, session = make_world()

    _, result = run(session, backend, [say(reply)], "hello")

    assert result.reply == reply


def test_a_confirmed_cancellation_can_be_reported_but_not_a_move():
    _, backend, session = make_world()
    _, staged = run(session, backend, cancel_script(), "cancel it")
    press_confirm_request(backend, session, staged.pending_action["id"])

    true_claim = "Your appointment has been cancelled."
    _, told = run(session, backend, [say(true_claim)], "did it go through?")
    _, moved = run(session, backend, [say("Your appointment has been moved.")], "and moved?")
    _, mine = run(session, backend, [say("I have cancelled it.")], "cancel it")

    assert told.reply == true_claim
    assert moved.reply == NOTHING_MOVED_REPLY
    assert mine.reply == NOTHING_CANCELLED_REPLY  # only the Confirm button cancels


def test_a_confirmed_move_can_be_reported_but_not_a_cancellation():
    _, backend, session = make_world()
    run(session, backend, show_new_times(), "Move my Tuesday slot")
    _, staged = run(session, backend, stage_reschedule(session), "the first one")
    press_confirm_request(backend, session, staged.pending_action["id"])

    true_claim = "Your appointment is rescheduled."
    _, told = run(session, backend, [say(true_claim)], "did it go through?")
    _, cancelled = run(session, backend, [say("It is cancelled.")], "and cancelled?")

    assert told.reply == true_claim
    assert cancelled.reply == NOTHING_CANCELLED_REPLY
