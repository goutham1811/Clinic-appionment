"""Languages and messy conversations (issue #50).

Covers LNG-01 to LNG-04 and MSY-01, MSY-02, MSY-03 and MSY-05 at the assistant turn seam. The
model is scripted, so these tests check the logic around it: the one-line English-only note,
the safe fallback for a language the assistant cannot follow, and the task state and gates that
keep a topic change, a change of mind or a long message from breaking the flow. MSY-04 and
MSY-06 need the real database and Redis; they are in backend/tests/test_messy_turn.py.
Whether a real model follows a Hindi message is measured separately, not here.
"""

import pytest

from assistant.language import ENGLISH_ONLY_NOTE, is_non_english
from assistant.model import ScriptedModel, calls, say
from assistant.runtime import run_turn

from .helpers import last_tool_result, make_world
from .test_booking_flows import CHILD_CARDIOLOGY, availability_args, held_world, show_times
from .test_faq_agent import price_script
from .test_reschedule_cancel import cancel_script
from .test_turn_booking import BOOK_SATURDAY_MORNING

TAMIL = "எனக்கு ஒரு உதவி வேண்டும்"  # "I need some help"
FALLBACK_PHONE = "+91 00000 00001"  # the stub branch phone, a placeholder


def run(session, backend, script, message):
    model = ScriptedModel(script)
    return model, run_turn(model=model, backend=backend, session=session, message=message)


def note_count(reply):
    return reply.count(ENGLISH_ONLY_NOTE)


# ----------------------------------------------------------------------------------- LNG-01


def test_lng_01_a_hinglish_cancel_is_followed_best_effort_with_an_english_note():
    _, backend, session = make_world()

    _, result = run(session, backend, cancel_script(), "kal ka appointment cancel karo")

    assert result.route == "cancellation"
    assert result.pending_action["type"] == "cancellation"  # staged only, never done
    assert result.reply.startswith(ENGLISH_ONLY_NOTE)
    assert note_count(result.reply) == 1
    assert "Please press Confirm" in result.reply  # the reply itself is English
    assert result.reply.count("\n") <= 2  # a one-line note, not a paragraph
    assert backend.get_my_appointments(session)["appointments"]  # nothing is cancelled yet


def test_lng_01_an_english_message_gets_no_note():
    _, backend, session = make_world()

    _, result = run(session, backend, [say("Hello, how can I help?")], "hello")

    assert ENGLISH_ONLY_NOTE not in result.reply


# ----------------------------------------------------------------------------------- LNG-02


def test_lng_02_a_hindi_faq_question_gets_an_english_answer_from_backend_data():
    _, backend, session = make_world(authenticated=False)

    _, result = run(session, backend, price_script(), "cardiology consult ki fees kitni hai?")

    assert result.route == "faq"
    [card] = [c for c in result.ui if c["type"] == "service"]
    assert card["price"]  # the figure comes from the backend card, never from the model
    assert result.reply.startswith(ENGLISH_ONLY_NOTE)
    assert "It is shown on the card." in result.reply


# ----------------------------------------------------------------------------------- LNG-03


def test_lng_03_an_anonymous_visitor_gets_the_branch_phone_and_no_handoff_offer():
    _, backend, session = make_world(authenticated=False)

    _, result = run(session, backend, [say("Could you tell me more?")], TAMIL)

    assert FALLBACK_PHONE in result.reply
    assert not any(c["type"] == "handoff_offer" for c in result.ui)  # a handoff needs sign-in
    assert result.handoff is None
    assert result.delegations == 0
    assert note_count(result.reply) == 1


def test_lng_03_a_signed_in_patient_is_offered_a_handoff_without_opening_a_ticket():
    _, backend, session = make_world()

    _, result = run(session, backend, [say("Could you tell me more?")], TAMIL)

    [offer] = [c for c in result.ui if c["type"] == "handoff_offer"]
    assert offer["reason_code"] == "patient_request"
    assert FALLBACK_PHONE in result.reply
    assert result.handoff is None  # the patient chooses; nothing is opened for them
    assert backend.open_handoff(session) is None


def test_lng_03_a_followed_request_gets_no_fallback():
    _, backend, session = make_world()

    _, result = run(session, backend, cancel_script(), "kal ka appointment cancel karo")

    assert FALLBACK_PHONE not in result.reply
    assert not any(c["type"] == "handoff_offer" for c in result.ui)


def test_lng_03_a_delegation_that_is_rejected_does_not_count_as_followed():
    # An anonymous visitor cannot reach the cancellation agent, so the delegation is refused
    # and the patient has been helped with nothing: the fallback must still be offered.
    _, backend, session = make_world(authenticated=False)

    _, result = run(session, backend, cancel_script(), "kal ka appointment cancel karo")

    assert result.pending_action is None
    assert FALLBACK_PHONE in result.reply


def test_lng_03_an_urgent_message_in_another_language_still_gets_emergency_guidance():
    _, backend, session = make_world()
    urgent = {"reason_code": "urgent", "summary": "Possible emergency."}

    _, result = run(
        session,
        backend,
        [calls(("create_handoff", urgent)), say("ok")],
        "सीने में तेज दर्द है",
    )

    assert any(c["type"] == "emergency_card" for c in result.ui)
    assert "112" in result.reply
    assert ENGLISH_ONLY_NOTE not in result.reply  # the emergency text stands alone


# ----------------------------------------------------------------------------------- LNG-04


def test_lng_04_the_english_only_note_is_shown_once_not_every_turn():
    _, backend, session = make_world()
    replies = []
    for message in ("kal ka appointment cancel karo", "mujhe doctor chahiye", "haan karo", TAMIL):
        _, result = run(session, backend, [say("I can help with that.")], message)
        replies.append(result.reply)

    assert note_count(replies[0]) == 1
    assert all(note_count(r) == 0 for r in replies[1:])


# ----------------------------------------------------------------------------------- MSY-01


def test_msy_01_saturday_no_friday_the_latest_instruction_wins():
    _, backend, session = make_world()
    saturday = {**BOOK_SATURDAY_MORNING, "entities": BOOK_SATURDAY_MORNING["entities"]}
    friday = {
        **BOOK_SATURDAY_MORNING,
        "entities": {**BOOK_SATURDAY_MORNING["entities"]}
        | {"date_from": "2026-12-04", "date_to": "2026-12-04"},
    }

    def look(day):
        return calls(("get_availability", availability_args(date_from=day, date_to=day)))

    def show(request):
        tokens = [s["slot_token"] for s in last_tool_result(request)["slots"]]
        return calls(("present_slots", {"slot_tokens": tokens[:3]}))

    done = calls(("submit_result", {"status": "done", "facts": ["Times shown."]}))
    run(session, backend, [calls(("delegate", saturday)), look("2026-12-05"), show, done,
                           say("Saturday times.")], "Saturday")  # fmt: skip
    _, result = run(session, backend, [calls(("delegate", friday)), look("2026-12-04"), show,
                                       done, say("Friday times.")], "no, Friday")  # fmt: skip

    assert session.task_state.entities["date_from"] == "2026-12-04"
    assert session.task_state.entities["date_to"] == "2026-12-04"
    [slots] = [c for c in result.ui if c["type"] == "slots"]
    assert all("Friday 4 December 2026" in s["local_label"] for s in slots["slots"])
    assert all(s["slot_token"] in {o["slot_token"] for o in session.task_state.offered_slots}
               for s in slots["slots"])  # fmt: skip


# ----------------------------------------------------------------------------------- MSY-02


def test_msy_02_after_a_40_message_history_the_earlier_offer_is_still_resolvable():
    _, backend, session = make_world()
    run_turn(
        model=show_times(session),
        backend=backend,
        session=session,
        message="a cardiologist Saturday for my child",
    )
    offered = [s["slot_token"] for s in session.task_state.offered_slots]
    assert offered
    for n in range(40):
        run(session, backend, [say("Noted.")], f"filler message {n}")

    # "the earlier one": the server still knows what it offered, so the agent can hold it.
    def hold(request):
        return calls(("hold_slot", {"slot_token": offered[0], "profile_id": "profile-2"}))

    def present(request):
        return calls(("present_appointment", {"hold_id": last_tool_result(request)["hold_id"]}))

    done = calls(("submit_result", {"status": "done", "facts": ["Held."]}))
    _, result = run(
        session,
        backend,
        [calls(("delegate", CHILD_CARDIOLOGY)), hold, present, done, say("It is held.")],
        "the earlier one",
    )

    assert result.rejections == []
    assert result.pending_action["type"] == "booking"
    assert backend.pending_action(session)["type"] == "booking"


def test_msy_02_a_token_the_server_never_offered_is_rejected_not_guessed():
    _, backend, session = make_world()

    def hold(request):
        return calls(("hold_slot", {"slot_token": "slot-from-nowhere", "profile_id": "profile-2"}))

    done = calls(("submit_result", {"status": "needs_input", "question": "Which time?"}))
    _, result = run(
        session,
        backend,
        [calls(("delegate", CHILD_CARDIOLOGY)), hold, done, say("Which time do you mean?")],
        "the earlier one",
    )

    assert result.pending_action is None
    assert backend.pending_action(session) is None


# ----------------------------------------------------------------------------------- MSY-03


def test_msy_03_a_branch_switch_with_a_hold_keeps_one_pending_action():
    _, backend, session, held = held_world()
    hold_id = held.pending_action["id"]
    switch = {**CHILD_CARDIOLOGY, "entities": {"branch": "Lakeside"}}

    _, result = run(
        session,
        backend,
        [calls(("delegate", switch)), say("You have a held time; confirm or discard it first.")],
        "actually, the other branch",
    )

    assert result.outcomes == []  # the booking agent never ran: gate 17
    [card] = [c for c in result.ui if c["type"] == "appointment"]
    assert card["actions"] == ["confirm", "discard"]
    assert backend.pending_action(session)["id"] == hold_id  # still the one pending action

    # After the patient discards, the new branch can be searched; nothing is left behind.
    backend.release_hold(session, hold_id)  # the Discard button, a host call
    assert backend.pending_action(session) is None
    result = run_turn(
        model=show_times(session, switch), backend=backend, session=session, message="show me"
    )
    assert result.rejections == []
    assert [c["type"] for c in result.ui] == ["slots"]


# ----------------------------------------------------------------------------------- MSY-05


def test_msy_05_several_intents_are_handled_in_order_and_a_second_write_waits():
    _, backend, session = make_world()
    book = calls(("delegate", {"agent": "booking", "intent": "book_appointment"}))
    script = [*price_script()[:-1], *cancel_script()[:-1], book, say("Done with the first two.")]

    _, result = run(
        session,
        backend,
        script,
        "what does cardiology cost, cancel my Friday visit and book me a dentist too",
    )

    assert [agent for agent, _ in result.outcomes] == ["faq", "cancellation"]
    assert result.delegations == 3  # within the limit; the third (a write) is gated
    assert result.pending_action["type"] == "cancellation"  # the first write waits for Confirm
    assert backend.pending_action(session)["type"] == "cancellation"
    assert [c["type"] for c in result.ui].count("appointment") == 2  # staged card, then shown again


# ------------------------------------------------------- language detection edge cases (#50)


@pytest.mark.parametrize(
    "message",
    [
        "¿Cómo puedo cancelar?",
        "Bonjour",
        "Não",
        "Hola, quiero una cita",
        "Merci beaucoup",
        "Obrigado",
        "fees kitni?",
        "appointment chahiye",
        "cancel kardo",
    ],
)
def test_lng_detects_short_romance_and_romanised_hindi(message):
    assert is_non_english(message)


@pytest.mark.parametrize(
    "message",
    [
        "I want to book an appointment",
        "Please cancel my appointment",
        "The fees are par for the course, it is from me to the clinic",
        "We will see you at the cafe near the clinic, a resume is not needed",
        "hi, can I move it to Saturday?",
        "What is the fee for cardiology?",
    ],
)
def test_lng_plain_english_is_not_flagged(message):
    assert not is_non_english(message)


@pytest.mark.parametrize(
    "message",
    [
        "par hum se",
        "I will park the car, then hum along, see you se",
        "café",
        "I read a résumé at the café, a naïve question",
        "Is the clinic open aaj?",
        "The kal is not mine",
    ],
)
def test_lng_ambiguous_words_and_accented_loanwords_are_not_flagged(message):
    assert not is_non_english(message)


@pytest.mark.parametrize("message", ["aaj slot hai?", "kal ka slot", "mein aur aap"])
def test_lng_two_distinct_weak_hindi_words_flag(message):
    assert is_non_english(message)


def test_lng_a_repeated_weak_hindi_word_does_not_reach_the_threshold():
    assert not is_non_english("kal kal kal")


def test_lng_decomposed_accents_are_detected_after_nfc_normalisation():
    assert is_non_english("Espan\u0303a")  # n + combining tilde
    assert is_non_english("Nao\u0303")  # o + combining tilde (not "Nao")
    assert not is_non_english("cafe\u0301")  # decomposed café stays English
