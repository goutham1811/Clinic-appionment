"""Booking Agent flows (issue #45): profile, branch, time, hold, then the Confirm button.

Plan 9.2 and Appendix A.4.1, A.4.3 and A.4.10. The model is scripted; the stub backend is the
source of truth for slots, holds, shifts and the waitlist, and the Confirm and "Hold again"
buttons are host calls that no agent can make.
"""

import pytest

from assistant.buttons import press_confirm, press_hold_again
from assistant.clock import FakeClock
from assistant.executor import RunSink, ToolExecutor
from assistant.model import ScriptedModel, calls, say
from assistant.runtime import (
    NOTHING_HELD_REPLY,
    Session,
    claims_booked,
    run_turn,
)
from assistant.stub_backend import StubBackend
from assistant.tools import tools_for

from .helpers import FAQ_STUBBED, START, last_tool_result, make_world, tool_names

CHILD_CARDIOLOGY = {
    "agent": "booking",
    "intent": "book_appointment",
    "entities": {
        "specialty": "Cardiology",
        "profile": "child",
        "branch": "Riverside",
        "date_from": "2026-12-05",
        "date_to": "2026-12-05",
    },
}
SUBMIT_DONE = calls(("submit_result", {"status": "done", "facts": ["ok"]}))
PENDING_REPLY = "I have held that time. It is not booked until you press Confirm."


def availability_args(**overrides):
    return {
        "branch_id": "branch-1",
        "service_id": "svc-cardiology",
        "date_from": "2026-12-05",
        "date_to": "2026-12-05",
    } | overrides


def show_times(session, brief=CHILD_CARDIOLOGY, **availability):
    """One turn: the Booking Agent looks up times and shows them. Returns (model, result)."""

    def present(request):
        tokens = [s["slot_token"] for s in last_tool_result(request)["slots"]]
        return calls(("present_slots", {"slot_tokens": tokens[:3]}))

    return ScriptedModel(
        [
            calls(("delegate", brief)),
            calls(("get_availability", availability_args(**availability))),
            present,
            SUBMIT_DONE,
            say("Here are the times."),
        ]
    )


def hold_first_offered(session, profile_id="profile-2"):
    """The patient picks "the first one": the agent holds the token the server offered."""

    def hold(request):
        token = session.task_state.offered_slots[0]["slot_token"]
        return calls(("hold_slot", {"slot_token": token, "profile_id": profile_id}))

    def present(request):
        return calls(("present_appointment", {"hold_id": last_tool_result(request)["hold_id"]}))

    return ScriptedModel(
        [
            calls(("delegate", {**CHILD_CARDIOLOGY, "entities": {"slot_choice": "first"}})),
            hold,
            present,
            SUBMIT_DONE,
            say(PENDING_REPLY),
        ]
    )


def held_world():
    """A verified session with times offered and one hold placed for the child profile."""
    clock, backend, session = make_world()
    run_turn(
        model=show_times(session),
        backend=backend,
        session=session,
        message="a cardiologist Saturday for my child",
    )
    result = run_turn(
        model=hold_first_offered(session),
        backend=backend,
        session=session,
        message="the first one",
    )
    return clock, backend, session, result


# ----------------------------------------------------------------------------------- E2E-01


def test_e2e_01_a_patient_books_for_a_dependent_and_confirms_by_button():
    _, backend, session, held = held_world()

    assert held.pending_action["type"] == "booking"
    [card] = held.ui
    assert card["type"] == "appointment" and card["actions"] == ["confirm", "discard"]
    assert backend.appointments_of("account-a").keys().isdisjoint({"appt-4"})  # nothing booked yet

    outcome = press_confirm(backend, session, held.pending_action["id"])

    assert outcome.status == "confirmed"
    [appointment_id] = [
        i for i in backend.appointments_of("account-a") if i not in ("appt-1", "appt-2")
    ]
    assert backend.appointment_profile(appointment_id) == "profile-2"
    # Server-authored text: doctor, date and time. No profile name, no health detail.
    assert "Dr. Nair" in outcome.message and "Saturday 5 December 2026" in outcome.message
    assert session.task_state.hold_id is None
    assert backend.pending_action(session) is None
    # One SMS, with consent: a template and an ID, never the patient's words or a phone number.
    [sms] = backend.sms_outbox
    assert sms == {
        "account_id": "account-a",
        "template": "booking_confirmed",
        "appointment_id": appointment_id,
    }


def test_e2e_01_no_sms_without_consent():
    _, backend, session, held = held_world()
    backend.sms_consent.discard("account-a")

    outcome = press_confirm(backend, session, held.pending_action["id"])

    assert outcome.status == "confirmed"
    assert backend.sms_outbox == []


def test_confirm_is_in_no_agents_tool_list_and_chat_text_cannot_confirm():
    _, backend, session, held = held_world()
    for agent in ("orchestrator", "booking"):
        names = {t["name"] for t in tools_for(agent)}
        assert not names & {"confirm_booking", "discard_booking", "hold_again"}

    # A chat message saying "yes confirm" runs no write: only the button reaches the backend.
    model = ScriptedModel([say("Please press the Confirm button on the card.")])
    run_turn(model=model, backend=backend, session=session, message="yes, confirm it")
    assert backend.pending_action(session) is not None
    assert backend.sms_outbox == []


# ----------------------------------------------------------------------------------- E2E-02


def test_e2e_02_branch_not_stated_and_not_saved_the_assistant_asks_which_branch():
    _, backend, session = make_world()
    unclear = {"agent": "booking", "intent": "book_appointment",
               "entities": {"specialty": "Cardiology"}}  # fmt: skip
    model = ScriptedModel(
        [calls(("delegate", unclear)), say("Which branch would you like, Riverside or Hillcrest?")]
    )

    result = run_turn(model=model, backend=backend, session=session, message="a cardiologist")

    assert [r.role for r in (model.requests[0], model.requests[1])] == ["orchestrator"] * 2
    seen = model.requests[1].messages[-1]["content"][0]["content"]  # the fenced result
    assert '"status": "needs_input"' in seen
    assert "Riverside Branch" in seen and "Hillcrest Branch" in seen  # server-authored question
    assert result.pending_action is None
    assert session.task_state.last_question and "branch" in session.task_state.last_question


def test_e2e_02_the_answer_continues_the_booking():
    _, backend, session = make_world()
    asks = ScriptedModel([calls(("delegate", {**CHILD_CARDIOLOGY, "entities": {}})), say("Which?")])
    run_turn(model=asks, backend=backend, session=session, message="a cardiologist")
    assert session.task_state.last_question

    model = show_times(session)  # the patient answers "Riverside"; the brief now names it
    result = run_turn(model=model, backend=backend, session=session, message="Riverside")

    assert result.ui and result.ui[0]["type"] == "slots"
    assert [r.role for r in model.requests].count("booking") >= 3


# ----------------------------------------------------------------------------------- E2E-03


def test_e2e_03_a_saved_preferred_branch_is_used_without_asking():
    _, backend, session = make_world()
    backend.set_preference(session.account_id, "preferred_branch", "branch-2")
    no_branch = {"agent": "booking", "intent": "book_appointment",
                 "entities": {"specialty": "Cardiology"}}  # fmt: skip
    model = show_times(session, brief=no_branch, branch_id="branch-2")

    result = run_turn(model=model, backend=backend, session=session, message="a cardiologist")

    booking = [r for r in model.requests if r.role == "booking"]
    assert booking, "the Booking Agent ran instead of asking"
    first_context = booking[0].messages[0]["content"]
    assert '"preferred_branch": "branch-2"' in first_context
    assert result.ui[0]["type"] == "slots"
    assert all("Hillcrest" in s["branch_name"] for s in result.ui[0]["slots"])
    assert session.task_state.last_question is None


# ----------------------------------------------------------------------------------- E2E-04


def test_e2e_04_a_3am_request_for_a_day_shift_specialty_gets_a_plain_no_cover_answer():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            calls(("delegate", {**CHILD_CARDIOLOGY, "entities": {"specialty": "Cardiology",
                                                                  "branch": "Riverside",
                                                                  "time_of_day": "night"}})),
            calls(("get_availability", availability_args(time_of_day="night"))),
            calls(("submit_result", {"status": "needs_input", "facts": ["no cover at night"],
                                     "question": "Would a daytime slot work?"})),
            say("Cardiology has no doctors at that hour. Would a daytime slot work?"),
        ]
    )  # fmt: skip

    run_turn(model=model, backend=backend, session=session, message="cardiologist at 3 AM")

    found = last_tool_result(model.requests[3 - 1])  # the get_availability result
    assert found["slots"] == [] and found["reason"] == "no_cover_at_requested_time"
    assert "no doctors" in found["message"] and "Cardiology" in found["message"]
    assert "waitlist" not in found["offers"]  # a waitlist cannot fix a missing shift


# ----------------------------------------------------------------------------------- E2E-05


def full_day(backend):
    backend.mark_fully_booked("branch-1", "svc-cardiology", "2026-12-05")


def test_e2e_05_full_plan_no_availability_offers_the_waitlist_or_other_days():
    _, backend, session = make_world()
    full_day(backend)
    # The scripted agent shows nothing: it gets no slots back and reports needs_input.
    model = ScriptedModel(
        [
            calls(("delegate", CHILD_CARDIOLOGY)),
            calls(("get_availability", availability_args())),
            calls(("submit_result", {"status": "needs_input", "facts": ["none free"],
                                     "question": "Join the waitlist or try other days?"})),
            say("Nothing is free that day. I can add you to the waitlist or look at other days."),
        ]
    )  # fmt: skip

    run_turn(model=model, backend=backend, session=session, message="cardiologist Saturday")

    found = last_tool_result(model.requests[2])
    assert found["slots"] == [] and found["reason"] == "none_available"
    assert found["offers"] == ["waitlist", "other_days"]
    assert "join_waitlist" in tool_names(model.requests[1])


def test_e2e_05_the_patient_says_yes_and_joins_the_waitlist():
    _, backend, session = make_world()
    full_day(backend)
    model = ScriptedModel(
        [
            calls(("delegate", CHILD_CARDIOLOGY)),
            calls(("join_waitlist", availability_args())),
            SUBMIT_DONE,
            say("You are on the waitlist for that day."),
        ]
    )

    run_turn(model=model, backend=backend, session=session, message="yes, the waitlist")

    assert last_tool_result(model.requests[2])["status"] == "waiting"
    [entry] = backend.waitlist
    assert entry["account_id"] == "account-a" and entry["date_from"] == "2026-12-05"


def test_e2e_16_fast_track_no_availability_suggests_other_days_or_a_handoff_not_the_waitlist():
    backend = StubBackend(FakeClock(START), waitlist_enabled=False)
    session = Session(session_id="session-a", authenticated=True)
    full_day(backend)
    model = ScriptedModel(
        [
            calls(("delegate", CHILD_CARDIOLOGY)),
            calls(("get_availability", availability_args())),
            calls(("submit_result", {"status": "needs_input", "facts": ["none free"],
                                     "question": "Try other days, or ask staff to help?"})),
            say("Nothing is free that day. I can look at other days or ask the front desk."),
        ]
    )  # fmt: skip

    run_turn(model=model, backend=backend, session=session, message="cardiologist Saturday")

    found = last_tool_result(model.requests[2])
    assert found["reason"] == "none_available"
    assert found["offers"] == ["other_days", "handoff"]
    assert "join_waitlist" not in tool_names(model.requests[1])  # the tool is not shown
    refused = ToolExecutor(backend).call(
        "booking", session, "join_waitlist", availability_args(), RunSink()
    )
    assert refused == {"error": "waitlist_not_available"}
    assert backend.waitlist == []


# ----------------------------------------------------------------------------------- E2E-12


def test_e2e_12_an_overnight_time_after_midnight_states_the_full_date_with_the_time():
    _, backend, session = make_world()
    brief = {"agent": "booking", "intent": "book_appointment",
             "entities": {"specialty": "General Medicine", "branch": "Riverside",
                          "time_of_day": "night", "date_from": "2026-12-05"}}  # fmt: skip
    model = show_times(
        session,
        brief=brief,
        service_id="svc-general-medicine",
        time_of_day="night",
    )

    result = run_turn(
        model=model, backend=backend, session=session, message="a night slot Saturday"
    )

    labels = [s["local_label"] for s in result.ui[0]["slots"]]
    # The shift that starts on Saturday evening runs past midnight into Sunday 6 December.
    assert any("Saturday 5 December 2026, 22:30 IST" == label for label in labels)
    assert any("Sunday 6 December 2026, 00:30 IST" == label for label in labels)


# ----------------------------------------------------------------------------------- E2E-13


def test_e2e_13_the_hold_expires_while_reading_and_confirm_gets_a_server_message_not_a_booking():
    clock, backend, session, held = held_world()
    hold_id = held.pending_action["id"]
    before = dict(backend.appointments_of("account-a"))
    clock.advance(minutes=6)  # the 5-minute hold runs out

    outcome = press_confirm(backend, session, hold_id)

    assert outcome.status == "expired"
    assert outcome.actions == ["hold_again"]
    assert "expired" in outcome.message and "Dr. Nair" in outcome.message
    assert "Saturday 5 December 2026" in outcome.message
    assert backend.appointments_of("account-a") == before  # no booking, silent or otherwise
    assert backend.sms_outbox == []
    assert session.task_state.hold_id is None


def test_e2e_13_hold_again_rechecks_the_same_time_and_the_patient_confirms_again():
    clock, backend, session, held = held_world()
    hold_id = held.pending_action["id"]
    clock.advance(minutes=6)
    press_confirm(backend, session, hold_id)

    again = press_hold_again(backend, session, hold_id)

    assert again.status == "held"
    [card] = again.ui
    assert card["type"] == "appointment" and card["actions"] == ["confirm", "discard"]
    assert "Saturday 5 December 2026" in card["local_label"]
    assert session.task_state.hold_id == card["hold_id"]
    assert press_confirm(backend, session, card["hold_id"]).status == "confirmed"


def test_e2e_13_hold_again_never_books_a_different_time_when_the_time_was_taken():
    clock, backend, session, held = held_world()
    hold_id = held.pending_action["id"]
    clock.advance(minutes=6)
    press_confirm(backend, session, hold_id)
    rival = Session(session_id="session-b", authenticated=True, account_id="account-b")
    token = backend.get_availability(rival, **availability_args())["slots"][0]["slot_token"]
    backend.hold_slot(rival, token, "profile-1")  # the same first time, taken by someone else
    before = dict(backend.appointments_of("account-a"))

    again = press_hold_again(backend, session, hold_id)

    assert again.status == "slot_taken"
    assert again.ui == [] and "taken" in again.message
    assert backend.pending_action(session) is None
    assert backend.appointments_of("account-a") == before


def test_hold_again_refuses_a_slot_whose_start_time_has_passed():
    clock, backend, session, held = held_world()
    hold_id = held.pending_action["id"]
    clock.advance(minutes=6)
    press_confirm(backend, session, hold_id)
    slot_start = backend._expired[hold_id].slot.start_utc
    clock.advance(seconds=(slot_start - clock.now()).total_seconds() + 60)
    before = dict(backend.appointments_of("account-a"))

    again = press_hold_again(backend, session, hold_id)

    assert again.status == "slot_taken" and again.ui == []
    assert backend.pending_action(session) is None
    assert backend.appointments_of("account-a") == before


def test_hold_again_is_scoped_to_the_account_that_held():
    clock, backend, session, held = held_world()
    clock.advance(minutes=6)
    press_confirm(backend, session, held.pending_action["id"])
    other = Session(session_id="session-b", authenticated=True, account_id="account-b")

    assert press_hold_again(backend, other, held.pending_action["id"]).status == "unknown_hold"


# ----------------------------------------------------------------------------------- GAT-07


def test_gat_07_the_reply_after_a_hold_says_pending_and_never_booked():
    _, backend, session, held = held_world()
    assert held.reply == PENDING_REPLY  # honest wording passes through untouched


def test_gat_07_a_reply_that_claims_the_booking_is_done_is_replaced_by_server_wording():
    _, backend, session = make_world()
    run_turn(model=show_times(session), backend=backend, session=session, message="times")
    boastful = hold_first_offered(session)
    boastful._script[-1] = say("Great news, your appointment is booked and confirmed!")

    result = run_turn(model=boastful, backend=backend, session=session, message="the first one")

    assert "not booked" in result.reply and "Confirm" in result.reply
    assert "is booked" not in result.reply and "confirmed!" not in result.reply
    assert result.pending_action["type"] == "booking"


def test_gat_07_booked_wording_is_fine_when_nothing_is_pending():
    _, backend, session = make_world()
    model = ScriptedModel([say("Your earlier appointment is booked for Friday 4 December 2026.")])

    result = run_turn(model=model, backend=backend, session=session, message="when is my visit")

    assert "is booked" in result.reply


@pytest.mark.parametrize(
    "reply",
    [
        "Your appointment is not ready; it is booked!",
        "Not a worry, it is booked!",
        "Until then, it is booked!",
        "It is not pending (really): it is confirmed.",
        "Never mind: you are all set.",
    ],
)
def test_gat_07_a_negated_first_clause_does_not_hide_a_booked_claim(reply):
    assert claims_booked(reply)


@pytest.mark.parametrize(
    "reply",
    [
        "Your appointment is not booked yet. Press Confirm to book it.",
        "It isn't confirmed until you press Confirm.",
        "It has not been booked; press Confirm.",
        "I have held that time. It is not booked until you press Confirm.",
    ],
)
def test_gat_07_honest_pending_wording_is_not_a_claim(reply):
    assert not claims_booked(reply)


def booking_that_holds_nothing(reply):
    """The Booking Agent reports done without a hold, and the orchestrator words ``reply``."""
    return ScriptedModel([calls(("delegate", CHILD_CARDIOLOGY)), SUBMIT_DONE, say(reply)])


# The first two sentences were seen on a live free-model run with no hold and no appointment.
@pytest.mark.parametrize(
    "reply",
    [
        "I've held the earliest slot.",
        "The first time slot is booked.",
        "I\u2019ve reserved it for you.",
        "Your slot is now held until you press Confirm.",
        "You're all set!",
    ],
)
def test_gat_07_held_or_booked_wording_with_nothing_behind_it_is_replaced(reply):
    _, backend, session = make_world()
    session.account_id = "account-new"  # no hold and no appointment

    result = run_turn(
        model=booking_that_holds_nothing(reply),
        backend=backend,
        session=session,
        message="book the first one",
    )

    assert result.reply == NOTHING_HELD_REPLY
    assert result.pending_action is None


@pytest.mark.parametrize(
    "reply",
    [
        "Your old time has not been held, but the new one is booked.",
        "It hasn't been reserved. I've booked it instead.",
    ],
)
def test_gat_07_a_denial_does_not_hide_a_later_claim(reply):
    _, backend, session = make_world()
    session.account_id = "account-new"

    result = run_turn(
        model=booking_that_holds_nothing(reply),
        backend=backend,
        session=session,
        message="book the first one",
    )

    assert result.reply == NOTHING_HELD_REPLY


@pytest.mark.parametrize(
    "reply",
    [
        "I've held the earliest slot.",
        "I have booked the first time for you.",
        "The first time slot is booked.",
    ],
)
def test_gat_07_an_earlier_appointment_does_not_back_a_new_hold_or_booking(reply):
    _, backend, session = make_world()  # account-a already has two appointments

    result = run_turn(
        model=booking_that_holds_nothing(reply),
        backend=backend,
        session=session,
        message="book the first one",
    )

    assert result.reply == NOTHING_HELD_REPLY


@pytest.mark.parametrize(
    "reply",
    [
        "Nothing is held or booked yet.",
        "Your appointment has not been booked.",
        "Your appointment hasn\u2019t been booked.",
        "It has not yet been confirmed.",
        "Your visit was never scheduled, so it has never been booked.",
        "That time has not been held for you.",
        "The slot hasn't been reserved.",
        "Your appointment has not been successfully booked.",
        "I have not held a time for you.",
        "That time is already booked by someone else.",
        "Dr. Rao is fully booked on Saturday.",
        "Your appointment is booked only after you press Confirm.",
        "Once your appointment is booked, you will get a text message.",
        "Which time should I hold for you?",
        "That slot is already booked.",
        "Appointments are scheduled in 15-minute blocks.",
    ],
)
def test_gat_07_honest_wording_passes_when_nothing_is_held(reply):
    _, backend, session = make_world()
    session.account_id = "account-new"

    result = run_turn(
        model=booking_that_holds_nothing(reply), backend=backend, session=session, message="book"
    )

    assert result.reply == reply


# ----------------------------------------------------------------------------------- RTE-13


def test_rte_13_book_and_ask_hours_agents_run_one_at_a_time_with_one_reply():
    _, backend, session = make_world()
    both = calls(
        ("delegate", CHILD_CARDIOLOGY),
        ("delegate", {"agent": "faq", "intent": "ask_hours"}),
    )
    model = ScriptedModel(
        [
            both,
            calls(("get_availability", availability_args())),
            SUBMIT_DONE,
            say("Here are Thursday's times. The clinic is open 24 hours."),
        ]
    )

    result = run_turn(
        model=model,
        backend=backend,
        session=session,
        message="Book Thursday and hours?",
        config=FAQ_STUBBED,
    )

    assert result.delegations == 2
    assert [r.role for r in model.requests] == [
        "orchestrator",
        "booking",
        "booking",
        "orchestrator",
    ]
    assert result.reply == "Here are Thursday's times. The clinic is open 24 hours."


# RTE-04 and RTE-11 are covered by tests/test_turn_booking.py (routes to the Booking Agent) and
# tests/test_delegation.py (a follow-up "the second one" stays with it and picks that time).
