# ruff: noqa: F401, F811
"""Messy conversations over HTTP (issue #50; plan A.4.11 MSY-04, MSY-06, and LNG over the wire).

Real PostgreSQL and Redis, with a scripted model and classifier. The point of these tests is that
the backend, not the chat window or the assistant's memory, is what keeps one pending action per
account (D19) and what survives a restarted cache (plan 4.4, 13).
"""

from datetime import timedelta

from assistant.model import calls, say
from sqlalchemy import text

from app.auth.sessions import create_session
from tests.test_assistant_turn import (
    PENDING_REPLY,
    booking_script,
    cards,
    clinic,
    count,
    event_types,
    rig_for,
    text_of,
)

BOOKING = {
    "agent": "booking",
    "intent": "book_appointment",
    "entities": {"specialty": "Test Specialty", "profile": "self", "branch": "Test Branch"},
}


def second_window(rig, patient):
    """A second login session for the same account: another chat window, another token."""
    with rig.db.begin() as conn:
        token, _, _ = create_session(conn, patient.account_id, rig.clock.now())
    return {"Authorization": f"Bearer {token}"}


def pending_holds(db) -> int:
    return count(db, "SELECT count(*) FROM pending_actions WHERE status = 'pending'")


def test_msy_04_the_second_chat_window_cannot_create_a_second_hold(rig_for, clinic, db):
    rig = rig_for(
        [
            *booking_script(clinic),
            calls(("delegate", BOOKING)),  # window two asks for another time
            say("You already have a time held. Press Confirm or Discard on it first."),
        ]
    )
    patient = rig.patient()
    window_two = second_window(rig, patient)
    [first_card] = cards(rig.events("I want to see a doctor tomorrow", patient.headers))
    assert pending_holds(db) == 1

    events = rig.events("book me one for the day after", window_two)

    [shown] = cards(events)  # the same hold, shown again with Confirm and Discard
    assert shown["id"] == first_card["id"] and shown["actions"] == ["confirm", "discard"]
    assert pending_holds(db) == 1
    assert count(db, "SELECT count(*) FROM appointments") == 0
    assert rig.get("/pending-action", window_two).json()["id"] == int(first_card["id"])


def test_msy_04_a_window_opened_after_the_hold_sees_it_too(rig_for, clinic, db):
    rig = rig_for([*booking_script(clinic), say("Hello again.")])
    patient = rig.patient()
    window_two = second_window(rig, patient)
    [card] = cards(rig.events("I want to see a doctor tomorrow", patient.headers))

    pending = rig.get("/pending-action", window_two).json()

    assert pending["id"] == int(card["id"])


def test_msy_06_a_cache_restart_loses_no_hold_and_the_assistant_asks_again(
    rig_for, clinic, db, redis_client
):
    rig = rig_for(
        [
            *booking_script(clinic),
            calls(("delegate", BOOKING)),
            say("Welcome back. Your held time is still waiting for Confirm or Discard."),
        ]
    )
    patient = rig.patient()
    [card] = cards(rig.events("I want to see a doctor tomorrow", patient.headers))

    redis_client.flushdb()  # Redis restarted; this test's database only
    rig.app.state.assistant_sessions.clear()  # and the server-held task state with it

    assert rig.get("/pending-action", patient.headers).json()["id"] == int(card["id"])
    assert pending_holds(db) == 1
    events = rig.events("book me one tomorrow", patient.headers)

    [shown] = cards(events)
    assert shown["id"] == card["id"] and shown["actions"] == ["confirm", "discard"]
    assert "still waiting" in text_of(events)
    assert event_types(events)[-1] == "done"
    # The patient can still press Confirm on the hold that survived.
    assert rig.post(f"/holds/{card['id']}/confirm", patient.headers).status_code == 200


def test_msy_06_a_staged_cancellation_survives_a_cache_restart(rig_for, clinic, db, redis_client):
    from app import changes
    from tests.factories import make_appointment

    rig = rig_for([calls(("delegate", BOOKING)), say("Press Confirm or Discard first.")])
    patient = rig.patient()
    with db.begin() as conn:
        appointment_id = make_appointment(
            conn,
            account_id=patient.account_id,
            profile_id=patient.profile_id,
            start_at=rig.clock.now() + timedelta(days=2),
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )
    staged = changes.request_cancel(
        db, account_id=patient.account_id, appointment_id=appointment_id, now=rig.clock.now()
    )

    redis_client.flushdb()

    events = rig.events("book me another one", patient.headers)
    [card] = cards(events)
    assert card["id"] == str(staged.id) and card["kind"] == "cancel"
    with db.connect() as conn:
        status = conn.execute(
            text("SELECT status FROM pending_actions WHERE id = :i"), {"i": staged.id}
        ).scalar_one()
    assert status == "pending"


def test_lng_over_http_a_message_in_another_language_gets_one_english_note(rig_for, clinic):
    note = "I can only reply in English for now"
    rig = rig_for([say("I can help with that."), say("Sure.")])
    patient = rig.patient()

    first = text_of(rig.events("kal ka appointment cancel karo", patient.headers))
    second = text_of(rig.events("mujhe doctor chahiye", patient.headers))

    assert first.startswith(note)
    assert note not in second


# ------------------------------------------------------------------ LNG-03/04 anonymous (#50)

NOTE = "I can only reply in English for now"
TAMIL = "எனக்கு ஒரு உதவி வேண்டும்"  # "I need some help"
ANON_HEADER = "X-Anonymous-Session"


def anon_say(rig, message, token=None):
    events = rig.events(message, {ANON_HEADER: token} if token else {})
    new_token = next((e["token"] for e in events if e["type"] == "anon_session"), token)
    return events, new_token


def offers(events):
    return [
        e["component"]
        for e in events
        if e["type"] == "ui" and e["component"].get("type") == "handoff_offer"
    ]


def test_lng_04_an_anonymous_visitor_gets_the_english_note_once_and_no_state_is_kept(
    rig_for, clinic
):
    rig = rig_for([say("Sure.")] * 3)

    first, token = anon_say(rig, "kal ka appointment cancel karo")
    second, token = anon_say(rig, "mujhe doctor chahiye", token)
    third, _ = anon_say(rig, "hello there", token)

    assert text_of(first).count(NOTE) == 1
    assert NOTE not in text_of(second)
    assert NOTE not in text_of(third)
    backend = rig.app.state.assistant_backend
    assert rig.app.state.assistant_sessions == {}
    assert backend._turn_branch == {} and backend._offered == {}


def test_lng_03_an_anonymous_visitor_gets_the_branch_phone_and_no_handoff_offer(
    rig_for, clinic, db
):
    rig = rig_for([say("Could you tell me more?")])

    events, _ = anon_say(rig, TAMIL)

    assert "+91" in text_of(events)  # the branch phone, read from the backend
    assert offers(events) == []
    assert count(db, "SELECT count(*) FROM handoffs") == 0


def test_lng_03_a_signed_in_patient_gets_a_handoff_offer_for_the_current_branch(rig_for, clinic):
    rig = rig_for([say("Could you tell me more?")])
    patient = rig.patient()

    events = rig.events(TAMIL, patient.headers)

    [offer] = offers(events)
    assert offer["branch_id"] == clinic.branch
    assert offer["reason_code"] == "patient_request"
