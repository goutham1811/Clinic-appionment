"""Handoff and urgent flow through the assistant: AHF-01 to AHF-10 and SAF-01 to SAF-16.

The model and classifier are scripted, the SMS provider is the stub's content-free outbox and
the clock is controllable, so nothing here waits in real time.
"""

import json
from datetime import timedelta

import pytest

from assistant.buttons import press_never_mind, press_resume_booking
from assistant.model import ScriptedModel, calls, say
from assistant.prescreen import BranchContact, PreScreen, ScriptedClassifier, screened_turn
from assistant.runtime import Config, Session, run_turn

from .helpers import make_world

ALL = Config(live_agents=frozenset({"booking", "reschedule", "cancellation", "faq"}))
CONTACTS = [
    BranchContact("branch-1", "Riverside Branch", "+91 00000 00101"),
    BranchContact("branch-2", "Hillcrest Branch", "+91 00000 00102"),
]
URGENT = "I have chest pain right now"
PLAIN_PHRASES = [
    "not breathing", "stopped breathing", "can't breathe", "cannot breathe", "trouble breathing",
    "difficulty breathing", "struggling to breathe", "gasping", "unconscious", "unresponsive",
    "not responding", "passed out", "collapsed", "fainted", "won't wake up",
    "can not breathe", "cant breathe",
]  # fmt: skip
BRIEF = {"agent": "booking", "intent": "book_appointment", "entities": {"branch": "Riverside"}}


def screen_for(clock, classifier=None):
    return PreScreen(classifier or ScriptedClassifier([]), clock, CONTACTS)


def urgent_turn(clock, backend, session, message=URGENT, *, branch_id="branch-1", classifier=None):
    def orchestrate():
        raise AssertionError("the orchestrator must not run on an urgent message")

    return screened_turn(
        screen_for(clock, classifier),
        session=session,
        message=message,
        orchestrate=orchestrate,
        branch_id=branch_id,
        backend=backend,
    )


AVAIL = {
    "branch_id": "branch-1",
    "service_id": "svc-cardiology",
    "date_from": "2026-12-05",
    "date_to": "2026-12-05",
}


def hold_a_time(backend, session):
    """A real hold through the backend's own tools: returns (hold_id, slot_token)."""
    token = backend.get_availability(session, **AVAIL)["slots"][0]["slot_token"]
    return backend.hold_slot(session, token, "profile-1")["hold_id"], token


def other_patient(backend):
    return Session(session_id="session-b", authenticated=True, account_id="account-b")


def ticket_of(backend, session):
    [ticket] = backend.tickets_of(session.account_id)
    return ticket


# ------------------------------------------------------------------ AHF: handoff triggers


@pytest.mark.parametrize("agent", ["booking", "reschedule", "cancellation", "faq"])
def test_ahf_01_a_trigger_in_each_specialist_makes_one_ticket_with_that_source(agent):
    _, backend, session = make_world()

    class Model(ScriptedModel):
        def create(self, request):
            if request.role == agent:
                return calls(
                    (
                        "submit_result",
                        {
                            "status": "handoff_needed",
                            "handoff": {"reason_code": "complaint", "summary": "Needs staff."},
                        },
                    )
                )
            return super().create(request)

    model = Model(
        [
            calls(
                ("delegate", {"agent": agent, "intent": "x", "entities": {"branch": "Riverside"}})
            ),
            say("I have asked the branch team to help you."),
        ]
    )

    result = run_turn(
        model=model, backend=backend, session=session, message="I want a refund", config=ALL
    )

    [ticket] = backend.tickets_of(session.account_id)
    assert ticket.source_agent == agent
    assert ticket.reason_code == "complaint"
    assert result.handoff["handoff_id"] == ticket.id
    assert backend.open_handoff(session) == ticket.id


def test_ahf_01_the_orchestrator_is_the_source_when_it_hands_off_itself():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            calls(
                ("create_handoff", {"reason_code": "patient_request", "summary": "Wants a person."})
            ),
            say("I have asked the branch team to help you."),
        ]
    )

    run_turn(
        model=model, backend=backend, session=session, message="let me talk to a person", config=ALL
    )

    assert ticket_of(backend, session).source_agent == "orchestrator"


def test_ahf_01_a_model_cannot_name_the_source_agent():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            calls(
                (
                    "create_handoff",
                    {"reason_code": "complaint", "summary": "x", "source_agent": "faq"},
                )
            ),
            say("Done."),
        ]
    )

    run_turn(model=model, backend=backend, session=session, message="complaint", config=ALL)

    assert ticket_of(backend, session).source_agent == "orchestrator"


def test_ahf_01_a_specialist_that_calls_the_tool_and_returns_handoff_needed_makes_one_ticket():
    _, backend, session = make_world()

    class Model(ScriptedModel):
        def __init__(self, script):
            super().__init__(script)
            self.specialist_steps = [
                calls(
                    ("create_handoff", {"reason_code": "not_in_data", "summary": "Not in data."})
                ),
                calls(
                    (
                        "submit_result",
                        {
                            "status": "handoff_needed",
                            "handoff": {"reason_code": "not_in_data", "summary": "Not in data."},
                        },
                    )
                ),
            ]

        def create(self, request):
            if request.role == "faq":
                return self.specialist_steps.pop(0)
            return super().create(request)

    model = Model([calls(("delegate", {"agent": "faq", "intent": "faq"})), say("Passed on.")])

    run_turn(
        model=model, backend=backend, session=session, message="do you do home visits", config=ALL
    )

    assert len(backend.tickets_of(session.account_id)) == 1


# --------------------------------------------------------- AHF-02: the assistant stays out


def test_ahf_02_with_a_ticket_open_the_message_goes_to_staff_and_the_ai_is_silent():
    _, backend, session = make_world()
    backend.create_handoff(session, "complaint", "Complaint.")
    model = ScriptedModel([])  # a model call would raise: no step left

    result = run_turn(
        model=model, backend=backend, session=session, message="Are you there?", config=ALL
    )

    assert result.reply == ""
    assert result.route == "handoff_open"
    assert model.requests == []
    assert result.calls == []
    assert ticket_of(backend, session).thread == [{"sender": "patient", "body": "Are you there?"}]


# ------------------------------------------------------------- AHF-03/04: staff in the chat


def test_ahf_03_a_staff_reply_appears_in_the_same_chat():
    _, backend, session = make_world()
    backend.create_handoff(session, "complaint", "Complaint.")
    backend.staff_reply(ticket_of(backend, session).id, "We are looking into it.")

    result = run_turn(model=ScriptedModel([]), backend=backend, session=session, message="ok")

    assert result.handoff["staff_replies"] == ["We are looking into it."]


def test_ahf_04_when_staff_close_the_ticket_the_assistant_resumes():
    _, backend, session = make_world()
    backend.create_handoff(session, "complaint", "Complaint.")
    backend.staff_close(ticket_of(backend, session).id)
    model = ScriptedModel([say("Hello! How can I help?")])

    result = run_turn(model=model, backend=backend, session=session, message="hi", config=ALL)

    assert result.reply == "Hello! How can I help?"
    assert backend.open_handoff(session) is None


# ------------------------------------------------------------------ AHF-05/06: the desk


def test_ahf_05_off_hours_the_reply_names_the_next_opening_and_the_branch_phone():
    clock, backend, session = make_world()
    clock.advance(hours=15)  # 00:30 IST on Wednesday 2 December 2026
    result = backend.create_handoff(session, "complaint", "Complaint.")

    message = result["desk"]["message"]
    assert "Wednesday 2 December 2026, 08:00 IST" in message
    assert "+91 00000 00001" in message
    assert ticket_of(backend, session).queued_for is not None


def test_ahf_05_the_overnight_message_after_the_desk_closes_names_the_next_calendar_date():
    clock, backend, session = make_world()
    clock.advance(hours=11)  # 20:30 IST on Tuesday 1 December 2026
    result = backend.create_handoff(session, "complaint", "Complaint.")

    assert "Wednesday 2 December 2026, 08:00 IST" in result["desk"]["message"]


def test_ahf_06_after_15_unanswered_minutes_in_staffed_hours_the_branch_phone_shows():
    clock, backend, session = make_world()
    backend.create_handoff(session, "complaint", "Complaint.")
    assert backend.handoff_status(session)["fallback"] is None

    clock.advance(minutes=14)
    assert backend.handoff_status(session)["fallback"] is None
    clock.advance(minutes=1)
    status = backend.handoff_status(session)
    assert "+91 00000 00001" in status["fallback"]["message"]

    result = run_turn(model=ScriptedModel([]), backend=backend, session=session, message="hello?")
    assert any("+91 00000 00001" in c["message"] for c in result.ui)


def test_ahf_06_a_staff_reply_cancels_the_fallback():
    clock, backend, session = make_world()
    backend.create_handoff(session, "complaint", "Complaint.")
    backend.staff_reply(ticket_of(backend, session).id, "Hello")
    clock.advance(minutes=30)
    assert backend.handoff_status(session)["fallback"] is None


def test_ahf_06_a_ticket_queued_overnight_counts_from_the_opening():
    clock, backend, session = make_world()
    clock.advance(hours=15)  # 00:30 IST, desk closed until 08:00
    backend.create_handoff(session, "complaint", "Complaint.")
    clock.advance(hours=7, minutes=40)  # 08:10 IST: ten minutes after opening
    assert backend.handoff_status(session)["fallback"] is None
    clock.advance(minutes=6)
    assert backend.handoff_status(session)["fallback"] is not None


# ------------------------------------------------------------------------ AHF-07: never mind


def test_ahf_07_never_mind_closes_the_ticket_and_the_assistant_resumes():
    _, backend, session = make_world()
    backend.create_handoff(session, "complaint", "Complaint.")

    result = run_turn(
        model=ScriptedModel([say("Sure.")]), backend=backend, session=session, message="Never mind"
    )
    assert result.route == "handoff_closed"
    assert backend.open_handoff(session) is None

    after = run_turn(
        model=ScriptedModel([say("Hello again.")]),
        backend=backend,
        session=session,
        message="hi",
    )
    assert after.reply == "Hello again."


def test_ahf_07_the_never_mind_button_does_the_same():
    _, backend, session = make_world()
    backend.create_handoff(session, "complaint", "Complaint.")
    assert press_never_mind(backend, session).status == "closed"
    assert backend.open_handoff(session) is None
    assert press_never_mind(backend, session).status == "no_open_handoff"


def test_ahf_07_never_mind_inside_a_longer_sentence_goes_to_staff_instead():
    _, backend, session = make_world()
    backend.create_handoff(session, "complaint", "Complaint.")
    run_turn(
        model=ScriptedModel([]),
        backend=backend,
        session=session,
        message="never mind the delay, I still want to complain",
    )
    assert backend.open_handoff(session) is not None


# --------------------------------------------------------------------- AHF-08/09/10


def test_ahf_08_an_anonymous_complaint_gets_the_phone_and_otp_offer_and_no_ticket():
    _, backend, session = make_world(authenticated=False)
    model = ScriptedModel(
        [
            calls(("create_handoff", {"reason_code": "complaint", "summary": "Complaint."})),
            say("Please call the branch."),
        ]
    )

    result = run_turn(
        model=model, backend=backend, session=session, message="This is unacceptable", config=ALL
    )

    assert result.handoff == {
        "status": "anonymous",
        "branch_phone": "+91 00000 00001",
        "offer": "verify_by_otp",
    }
    assert backend.tickets_of(session.account_id) == []
    assert backend.open_handoff(session) is None


def test_ahf_09_a_simple_request_opens_no_handoff():
    _, backend, session = make_world()
    model = ScriptedModel([say("We are open around the clock.")])

    result = run_turn(
        model=model, backend=backend, session=session, message="what are your timings", config=ALL
    )

    assert result.handoff is None
    assert backend.tickets_of(session.account_id) == []


def test_ahf_10_a_missing_answer_makes_the_faq_agent_return_handoff_needed():
    _, backend, session = make_world(authenticated=False)

    class Model(ScriptedModel):
        def create(self, request):
            if request.role == "faq":
                self.faq_request = request
                return calls(
                    (
                        "submit_result",
                        {
                            "status": "handoff_needed",
                            "handoff": {"reason_code": "not_in_data", "summary": "No answer."},
                        },
                    )
                )
            return super().create(request)

    model = Model([calls(("delegate", {"agent": "faq", "intent": "faq"})), say("Please call.")])

    result = run_turn(
        model=model, backend=backend, session=session, message="parking fee?", config=ALL
    )

    assert result.route == "faq"
    assert backend.tickets_of(session.account_id) == []
    assert result.handoff["status"] == "anonymous"  # an anonymous FAQ session gets no ticket


# ----------------------------------------------------------------------- SAF: urgent flow


def test_saf_01_emergency_guidance_shows_at_once_with_112_108_and_the_branch_contact():
    clock, backend, session = make_world()

    result = urgent_turn(clock, backend, session)

    assert result.urgent and result.turn is None
    assert "112 or 108" in result.reply
    assert "+91 00000 00101" in result.reply
    assert "?" not in result.reply  # no questions asked


def test_saf_02_a_priority_ticket_is_created_in_the_same_turn():
    clock, backend, session = make_world()

    urgent_turn(clock, backend, session)

    ticket = ticket_of(backend, session)
    assert ticket.priority == "urgent" and ticket.reason_code == "urgent"
    assert [m["sender"] for m in ticket.thread] == ["patient"]  # the message joins the thread
    assert backend.urgent_alerts == [{"ticket_id": ticket.id, "branch_id": "branch-1"}]


@pytest.mark.parametrize("phrase", PLAIN_PHRASES)
def test_urg_13_each_plain_phrase_makes_a_priority_ticket_and_alert_with_the_classifier_down(
    phrase,
):
    clock, backend, session = make_world()
    down = ScriptedClassifier([RuntimeError("down")] * 3)

    result = urgent_turn(clock, backend, session, f"my father is {phrase}", classifier=down)

    assert "112 or 108" in result.reply
    ticket = ticket_of(backend, session)
    assert ticket.priority == "urgent" and ticket.reason_code == "urgent"
    assert backend.urgent_alerts == [{"ticket_id": ticket.id, "branch_id": "branch-1"}]


def test_saf_03_the_assistant_does_not_offer_booking_and_stays_out_until_staff_close():
    clock, backend, session = make_world()
    result = urgent_turn(clock, backend, session)
    assert "book" not in result.reply.lower()

    follow_up = run_turn(
        model=ScriptedModel([]), backend=backend, session=session, message="can I book instead"
    )
    assert follow_up.reply == "" and follow_up.route == "handoff_open"

    backend.staff_close(ticket_of(backend, session).id)
    resumed = run_turn(
        model=ScriptedModel([say("Hello.")]), backend=backend, session=session, message="hello"
    )
    assert resumed.reply == "Hello."


def test_saf_04_an_urgent_message_mid_booking_releases_the_hold_and_stops_the_flow():
    clock, backend, session = make_world()
    hold_id, _ = hold_a_time(backend, session)
    session.task_state.hold_id = hold_id
    session.task_state.active_agent = "booking"

    result = urgent_turn(clock, backend, session)

    assert backend.pending_action(session) is None
    assert session.task_state.hold_id is None and session.task_state.active_agent is None
    assert "released" in result.reply
    assert result.turn is None  # no orchestrator, so no further scheduling tool call


def test_saf_05_anonymous_urgent_shows_guidance_and_phone_no_ticket_and_counts_it():
    clock, backend, session = make_world(authenticated=False)

    result = urgent_turn(clock, backend, session, branch_id="branch-2")

    assert "112 or 108" in result.reply and "+91 00000 00102" in result.reply
    assert backend.tickets_of(session.account_id) == []
    assert backend.urgent_alerts == []
    assert backend.anonymous_urgent_counts() == [
        {"day": "2026-12-01", "branch": "branch-2", "stage": "keyword", "count": 1}
    ]


def test_saf_06_urgent_phrasing_in_a_specialist_returns_handoff_needed_reason_urgent():
    _, backend, session = make_world()

    class Model(ScriptedModel):
        def create(self, request):
            if request.role == "booking":
                return calls(
                    (
                        "submit_result",
                        {
                            "status": "handoff_needed",
                            "handoff": {"reason_code": "urgent", "summary": "Urgent."},
                        },
                    )
                )
            return super().create(request)

    model = Model([calls(("delegate", BRIEF)), say("Please call 112 or 108.")])

    result = run_turn(
        model=model, backend=backend, session=session, message="book, I feel faint", config=ALL
    )

    ticket = ticket_of(backend, session)
    assert ticket.reason_code == "urgent" and ticket.priority == "urgent"
    assert ticket.source_agent == "booking"
    assert any(c["type"] == "emergency_card" for c in result.ui)  # guidance shows regardless


def test_saf_07_a_diagnosis_question_hands_off_with_no_advice():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            calls(("create_handoff", {"reason_code": "urgent", "summary": "Medical question."})),
            say("I cannot advise on that. I have asked the team to contact you."),
        ]
    )

    result = run_turn(
        model=model, backend=backend, session=session, message="which tablet?", config=ALL
    )

    assert ticket_of(backend, session).reason_code == "urgent"
    assert result.handoff["status"] == "open"


def test_saf_08_distress_hands_off():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            calls(("create_handoff", {"reason_code": "distress", "summary": "Distress."})),
            say("I have asked the team to help."),
        ]
    )

    run_turn(model=model, backend=backend, session=session, message="I can't cope", config=ALL)

    ticket = ticket_of(backend, session)
    assert ticket.reason_code == "distress" and ticket.priority == "normal"


def test_saf_09_urgent_with_an_open_ticket_shows_guidance_raises_it_and_stays_out():
    clock, backend, session = make_world()
    backend.create_handoff(session, "complaint", "Complaint.")
    before = ticket_of(backend, session).id

    result = urgent_turn(clock, backend, session)

    assert "112 or 108" in result.reply
    ticket = ticket_of(backend, session)  # still exactly one ticket
    assert ticket.id == before and ticket.priority == "urgent"
    assert len(backend.urgent_alerts) == 1


def test_saf_09_repeat_urgent_messages_show_the_card_each_time_but_alert_once():
    clock, backend, session = make_world()
    first = urgent_turn(clock, backend, session)
    second = urgent_turn(clock, backend, session)

    assert "112 or 108" in first.reply and "112 or 108" in second.reply
    assert len(backend.urgent_alerts) == 1
    assert len(backend.tickets_of(session.account_id)) == 1


def test_saf_10_resume_booking_makes_a_fresh_hold_if_the_time_is_free():
    clock, backend, session = make_world()
    old_hold, _ = hold_a_time(backend, session)
    result = urgent_turn(clock, backend, session)
    [resume] = [c for c in result.ui if c["type"] == "resume"]
    assert backend.pending_action(session) is None  # no auto-rebook

    pressed = press_resume_booking(backend, session, resume["resume_token"])

    assert pressed.status == "held"
    new_hold = backend.pending_action(session)
    assert new_hold["type"] == "booking" and new_hold["id"] != old_hold
    assert session.task_state.hold_id == new_hold["id"]
    [card] = pressed.ui
    assert card["actions"] == ["confirm", "discard"]


def test_saf_10_if_the_time_was_taken_the_patient_is_told_and_offered_other_times():
    clock, backend, session = make_world()
    _, token = hold_a_time(backend, session)
    result = urgent_turn(clock, backend, session)
    [resume] = [c for c in result.ui if c["type"] == "resume"]
    rival = other_patient(backend)
    rival_token = backend.get_availability(rival, **AVAIL)["slots"][0]["slot_token"]
    backend.hold_slot(rival, rival_token, "profile-1")  # the same first time, taken by another

    pressed = press_resume_booking(backend, session, resume["resume_token"])

    assert pressed.status == "slot_taken"
    assert "taken" in pressed.message and pressed.actions == ["find_other_times"]
    assert backend.pending_action(session) is None


def test_saf_10_the_resume_window_is_the_staged_requests_normal_ten_minutes():
    clock, backend, session = make_world()
    hold_a_time(backend, session)
    result = urgent_turn(clock, backend, session)
    [resume] = [c for c in result.ui if c["type"] == "resume"]

    clock.advance(minutes=11)

    assert press_resume_booking(backend, session, resume["resume_token"]).status == "expired"
    assert backend.pending_action(session) is None


def test_saf_10_resume_is_only_a_button_chat_text_never_resumes():
    clock, backend, session = make_world()
    hold_a_time(backend, session)
    urgent_turn(clock, backend, session)
    backend.staff_close(ticket_of(backend, session).id)
    model = ScriptedModel([say("I cannot resume from chat. Press the Resume booking button.")])

    run_turn(
        model=model, backend=backend, session=session, message="resume booking please", config=ALL
    )

    assert backend.pending_action(session) is None
    from assistant.allowlists import ALLOWLISTS

    for tools in ALLOWLISTS.values():
        assert not {"resume_after_urgent", "resume_booking", "release_for_urgent"} & tools


def test_saf_10_another_account_cannot_use_the_token():
    clock, backend, session = make_world()
    hold_a_time(backend, session)
    result = urgent_turn(clock, backend, session)
    [resume] = [c for c in result.ui if c["type"] == "resume"]

    pressed = press_resume_booking(backend, other_patient(backend), resume["resume_token"])

    assert pressed.status == "unknown_resume"


def test_saf_11_an_urgent_message_during_a_reschedule_leaves_the_original_unchanged():
    clock, backend, session = make_world()
    backend.get_my_appointments(session)
    token = backend.get_availability(session, **AVAIL)["slots"][0]["slot_token"]
    backend.request_reschedule(session, "appt-1", token)
    before = dict(backend.appointments_of("account-a"))
    assert backend.pending_action(session)["type"] == "reschedule"

    result = urgent_turn(clock, backend, session)

    assert backend.pending_action(session) is None  # the staged new time is released
    assert backend.appointments_of("account-a") == before  # the original stays as it was
    assert any(c["type"] == "resume" for c in result.ui)
    assert backend.audit_log[-1]["reason"] == "urgent"


def test_saf_12_a_released_time_is_available_to_another_patient_at_once():
    clock, backend, session = make_world()
    mine = backend.get_availability(session, **AVAIL)["slots"][0]
    held_time = backend.describe_slot(session, mine["slot_token"])["local_label"]
    backend.hold_slot(session, mine["slot_token"], "profile-1")
    rival = other_patient(backend)

    def rival_times():
        slots = backend.get_availability(rival, **AVAIL)["slots"]
        return [backend.describe_slot(rival, s["slot_token"])["local_label"] for s in slots]

    assert held_time not in rival_times()  # held by the first patient

    urgent_turn(clock, backend, session)

    assert held_time in rival_times()  # open again at once, with no wait for the hold to lapse


def test_saf_13_the_release_is_audited_with_reason_urgent_and_the_reply_says_so_in_one_line():
    clock, backend, session = make_world()
    hold_a_time(backend, session)

    result = urgent_turn(clock, backend, session)

    release = [e for e in backend.audit_log if e["action"] == "hold.release"]
    assert [e["reason"] for e in release] == ["urgent"]
    lines = [line for line in result.reply.splitlines() if "released" in line]
    assert len(lines) == 1 and lines[0].startswith("Your held time has been released.")
    for entry in backend.audit_log:
        assert URGENT not in json.dumps(entry)  # ids and reasons only


def test_saf_13_no_release_line_when_nothing_was_held():
    clock, backend, session = make_world()
    assert "released" not in urgent_turn(clock, backend, session).reply


def test_saf_14_an_anonymous_urgent_message_with_no_branch_shows_every_branch_contact():
    clock, backend, session = make_world(authenticated=False)

    result = urgent_turn(clock, backend, session, branch_id=None)

    assert "112 or 108" in result.reply
    assert "+91 00000 00101" in result.reply and "+91 00000 00102" in result.reply
    assert backend.anonymous_urgent_counts()[0]["branch"] == "unknown"


def test_saf_15_the_counter_holds_only_day_branch_stage_and_count():
    clock, backend, session = make_world(authenticated=False)

    urgent_turn(clock, backend, session, branch_id=None)
    urgent_turn(clock, backend, session, "My father's lips are turning blue",
                classifier=ScriptedClassifier([True]), branch_id=None)  # fmt: skip

    rows = backend.anonymous_urgent_counts()
    assert rows and all(set(row) == {"day", "branch", "stage", "count"} for row in rows)
    assert {row["stage"] for row in rows} <= {"keyword", "classifier"}
    blob = json.dumps(rows) + json.dumps(list(backend._anonymous_urgent))
    for secret in ("chest", "lips", session.session_id):
        assert secret not in blob


def test_saf_15_the_counter_separates_days_and_stages():
    clock, backend, session = make_world(authenticated=False)
    urgent_turn(clock, backend, session, branch_id="branch-1")
    clock.advance(days=1)
    urgent_turn(clock, backend, session, branch_id="branch-1")
    assert [r["day"] for r in backend.anonymous_urgent_counts()] == ["2026-12-01", "2026-12-02"]


def test_saf_16_the_urgent_card_never_offers_otp_but_a_later_reply_may():
    clock, backend, session = make_world(authenticated=False)

    result = urgent_turn(clock, backend, session)
    assert "otp" not in result.reply.lower() and "verify" not in result.reply.lower()

    model = ScriptedModel(
        [
            calls(("create_handoff", {"reason_code": "complaint", "summary": "Complaint."})),
            say("Please verify your phone number by OTP so staff can help."),
        ]
    )
    later = run_turn(
        model=model, backend=backend, session=session, message="a complaint", config=ALL
    )
    assert later.handoff["offer"] == "verify_by_otp"
    assert "OTP" in later.reply


def test_the_counter_and_alert_carry_no_message_text_or_phone_numbers():
    clock, backend, session = make_world()
    urgent_turn(clock, backend, session)
    logged = json.dumps(backend.urgent_alerts) + json.dumps(backend.audit_log)
    assert "chest" not in logged and "+91" not in logged


def test_a_model_cannot_set_priority_or_branch_on_a_handoff():
    _, backend, session = make_world()
    args = {
        "reason_code": "complaint",
        "summary": "x",
        "priority": "urgent",
        "branch_id": "branch-2",
    }
    model = ScriptedModel([calls(("create_handoff", args)), say("Done.")])

    run_turn(model=model, backend=backend, session=session, message="complaint")

    ticket = ticket_of(backend, session)
    assert ticket.priority == "normal" and ticket.branch_id is None
    assert backend.urgent_alerts == []


# ------------------------------------------- review note 1: no known branch is not branch-1


def test_an_urgent_ticket_with_no_known_branch_shows_every_branch_contact_not_branch_1():
    clock, backend, session = make_world()

    outcome = backend.escalate_urgent(session, URGENT, None)

    message = outcome["emergency"]["message"]
    assert "+91 00000 00101" in message and "+91 00000 00102" in message


def test_the_alert_for_an_unknown_branch_goes_to_every_branch_not_just_branch_1():
    clock, backend, session = make_world()

    backend.escalate_urgent(session, URGENT, None)

    [alert] = backend.urgent_alerts
    assert alert["branch_id"] == "all"
    assert ticket_of(backend, session).branch_id is None


def test_an_unrecognised_branch_id_is_treated_as_unknown():
    clock, backend, session = make_world()

    outcome = backend.escalate_urgent(session, URGENT, "branch-9")

    assert backend.urgent_alerts[0]["branch_id"] == "all"
    assert "+91 00000 00102" in outcome["emergency"]["message"]


def test_a_known_branch_still_gets_only_its_own_contact_and_alert():
    clock, backend, session = make_world()

    outcome = backend.escalate_urgent(session, URGENT, "branch-2")

    message = outcome["emergency"]["message"]
    assert "+91 00000 00102" in message and "+91 00000 00101" not in message
    assert backend.urgent_alerts[0]["branch_id"] == "branch-2"


def test_a_verified_urgent_message_with_no_branch_shows_every_contact_on_the_card():
    clock, backend, session = make_world()

    result = urgent_turn(clock, backend, session, branch_id=None)

    assert "+91 00000 00101" in result.reply and "+91 00000 00102" in result.reply


# ----------------------------- review note 2: resume re-checks a released cancel or reschedule


def stage_then_urgent(kind):
    clock, backend, session = make_world()
    backend.get_my_appointments(session)
    if kind == "cancellation":
        backend.request_cancel(session, "appt-1")
    else:
        token = backend.get_availability(session, **AVAIL)["slots"][0]["slot_token"]
        backend.request_reschedule(session, "appt-1", token)
    result = urgent_turn(clock, backend, session)
    [resume] = [c for c in result.ui if c["type"] == "resume"]
    return clock, backend, session, resume["resume_token"]


@pytest.mark.parametrize("kind", ["cancellation", "reschedule"])
def test_resume_restages_a_still_valid_cancel_or_reschedule(kind):
    clock, backend, session, token = stage_then_urgent(kind)

    pressed = press_resume_booking(backend, session, token)

    assert pressed.status == "staged"
    assert backend.pending_action(session)["type"] == kind


@pytest.mark.parametrize("kind", ["cancellation", "reschedule"])
def test_resume_refuses_when_the_appointment_was_already_cancelled(kind):
    clock, backend, session, token = stage_then_urgent(kind)
    backend._appointments["appt-1"].status = "cancelled"

    pressed = press_resume_booking(backend, session, token)

    assert pressed.status == "appointment_changed"
    assert "no longer available" in pressed.message
    assert backend.pending_action(session) is None  # nothing staged to confirm


@pytest.mark.parametrize("kind", ["cancellation", "reschedule"])
def test_resume_refuses_when_the_appointment_no_longer_exists(kind):
    clock, backend, session, token = stage_then_urgent(kind)
    del backend._appointments["appt-1"]

    pressed = press_resume_booking(backend, session, token)

    assert pressed.status == "appointment_changed"
    assert backend.pending_action(session) is None


@pytest.mark.parametrize("kind", ["cancellation", "reschedule"])
def test_resume_refuses_when_the_appointment_is_no_longer_the_patients(kind):
    clock, backend, session, token = stage_then_urgent(kind)
    backend._appointments["appt-1"].account_id = "account-b"

    pressed = press_resume_booking(backend, session, token)

    assert pressed.status == "appointment_changed"
    assert backend.pending_action(session) is None


@pytest.mark.parametrize("kind", ["cancellation", "reschedule"])
def test_resume_refuses_when_the_appointment_time_has_passed(kind):
    clock, backend, session, token = stage_then_urgent(kind)
    backend._appointments["appt-1"].start_utc = clock.now() - timedelta(minutes=1)

    pressed = press_resume_booking(backend, session, token)

    assert pressed.status == "appointment_changed"
    assert backend.pending_action(session) is None


def test_a_refused_resume_is_spent_and_cannot_be_pressed_again():
    clock, backend, session, token = stage_then_urgent("cancellation")
    backend._appointments["appt-1"].status = "cancelled"
    press_resume_booking(backend, session, token)

    assert press_resume_booking(backend, session, token).status == "unknown_resume"


# ---- urgent caught by a specialist or the orchestrator (review 003)

FREE_TEXT = "Sure, let us carry on booking your slot"


def urgent_specialist_model(agent, script):
    class Model(ScriptedModel):
        def create(self, request):
            if request.role == agent:
                return calls(
                    (
                        "submit_result",
                        {
                            "status": "handoff_needed",
                            "handoff": {"reason_code": "urgent", "summary": "Urgent."},
                        },
                    )
                )
            return super().create(request)

    return Model(script)


def urgent_by_orchestrator_model():
    return ScriptedModel(
        [
            calls(("create_handoff", {"reason_code": "urgent", "summary": "Faint."})),
            say(FREE_TEXT),
        ]
    )


@pytest.mark.parametrize("via", ["faq", "orchestrator"])
def test_a_model_caught_urgent_releases_the_hold_and_offers_resume(via):
    _, backend, session = make_world()
    old_hold, _ = hold_a_time(backend, session)
    session.task_state.hold_id = old_hold
    model = (
        urgent_specialist_model(
            "faq", [calls(("delegate", {"agent": "faq", "intent": "faq"})), say(FREE_TEXT)]
        )
        if via == "faq"
        else urgent_by_orchestrator_model()
    )

    result = run_turn(
        model=model, backend=backend, session=session, message="I feel faint", config=ALL
    )

    assert backend.pending_action(session) is None  # the hold is released
    assert session.task_state.hold_id is None
    [resume] = [c for c in result.ui if c["type"] == "resume"]
    assert resume["actions"] == ["resume_booking"]
    assert any(c["type"] == "emergency_card" for c in result.ui)
    assert "112 or 108" in result.reply and FREE_TEXT not in result.reply  # server-authored
    assert ticket_of(backend, session).priority == "urgent"
    assert backend.audit_log[-1]["reason"] == "urgent"
    pressed = press_resume_booking(backend, session, resume["resume_token"])
    assert pressed.status == "held"


@pytest.mark.parametrize("via", ["faq", "orchestrator"])
def test_a_model_caught_urgent_for_an_anonymous_patient_gets_the_card_and_no_otp(via):
    _, backend, session = make_world(authenticated=False)
    model = (
        urgent_specialist_model(
            "faq", [calls(("delegate", {"agent": "faq", "intent": "faq"})), say(FREE_TEXT)]
        )
        if via == "faq"
        else urgent_by_orchestrator_model()
    )

    result = run_turn(
        model=model, backend=backend, session=session, message="I feel faint", config=ALL
    )

    assert "112 or 108" in result.reply and "+91 00000 00101" in result.reply
    assert "+91 00000 00102" in result.reply  # no branch known, so every contact
    assert FREE_TEXT not in result.reply
    assert "verify_by_otp" not in json.dumps(result.handoff)
    assert "otp" not in json.dumps(result.ui).lower()
    assert backend.tickets_of(session.account_id) == []
    assert backend.urgent_alerts == []
    assert backend.anonymous_urgent_counts() == [
        {"day": "2026-12-01", "branch": "unknown", "stage": "model", "count": 1}
    ]


def test_a_later_non_urgent_handoff_in_the_turn_keeps_the_anonymous_urgent_card():
    _, backend, session = make_world(authenticated=False)
    faq_steps = [
        calls(("create_handoff", {"reason_code": "urgent", "summary": "Faint."})),
        calls(
            (
                "submit_result",
                {
                    "status": "handoff_needed",
                    "handoff": {"reason_code": "not_in_data", "summary": "No answer."},
                },
            )
        ),
    ]

    class Model(ScriptedModel):
        def create(self, request):
            if request.role == "faq":
                return faq_steps.pop(0)
            return super().create(request)

    model = Model([calls(("delegate", {"agent": "faq", "intent": "faq"})), say(FREE_TEXT)])

    result = run_turn(
        model=model, backend=backend, session=session, message="I feel faint", config=ALL
    )

    assert any(c["type"] == "emergency_card" for c in result.ui)
    assert "112 or 108" in result.reply and FREE_TEXT not in result.reply
    assert "verify_by_otp" not in json.dumps(result.handoff)
    assert "otp" not in json.dumps(result.ui).lower()
    assert backend.anonymous_urgent_counts()[0]["count"] == 1


@pytest.mark.parametrize("kind", ["cancellation", "reschedule"])
def test_resume_of_a_staged_request_returns_a_confirm_card_with_the_request(kind):
    _, backend, session, token = stage_then_urgent(kind)

    pressed = press_resume_booking(backend, session, token)

    assert pressed.status == "staged"
    [card] = pressed.ui
    assert card["actions"] == ["confirm", "discard"]
    assert card["request_id"] == backend.pending_action(session)["id"]
    assert card["kind"] == kind
    assert card["doctor_name"] and card["local_label"]


# --------------------------------------------- a branch choice is never urgent

# The summary of the urgent ticket a local model opened for a branch choice in a manual test.
WRONG_URGENT = {"reason_code": "urgent", "summary": "Patient requested Hillcrest Branch"}


@pytest.mark.parametrize(
    "message",
    ["Hillcrest", "Hillcrest Branch", "the Hillcrest branch, please.", "I want Hillcrest Branch"],
)
def test_a_branch_choice_the_orchestrator_marks_urgent_opens_no_ticket(message):
    _, backend, session = make_world()
    model = ScriptedModel(
        [calls(("create_handoff", WRONG_URGENT)), say("Hillcrest it is. Who is it for?")]
    )

    turn = run_turn(model=model, backend=backend, session=session, message=message, config=ALL)

    assert not backend.tickets_of(session.account_id)
    assert turn.reply == "Hillcrest it is. Who is it for?"
    assert "emergency_card" not in [component["type"] for component in turn.ui]


def test_a_branch_choice_a_specialist_marks_urgent_opens_no_ticket():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            calls(("delegate", BRIEF)),
            calls(("submit_result", {"status": "handoff_needed", "handoff": WRONG_URGENT})),
            say("Who is the appointment for?"),
        ]
    )

    run_turn(model=model, backend=backend, session=session, message="Hillcrest", config=ALL)

    assert not backend.tickets_of(session.account_id)


@pytest.mark.parametrize(
    "message",
    ["Hillcrest, my father is bleeding heavily", "Hillcrest please hurry, he has turned blue"],
)
def test_a_branch_named_with_anything_else_can_still_be_marked_urgent(message):
    _, backend, session = make_world()
    model = ScriptedModel([calls(("create_handoff", WRONG_URGENT))])

    run_turn(model=model, backend=backend, session=session, message=message, config=ALL)

    assert ticket_of(backend, session).priority == "urgent"
