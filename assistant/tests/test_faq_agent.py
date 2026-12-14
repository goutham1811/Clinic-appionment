"""Orchestrator routing and the FAQ Agent (issue #44).

Covers RTE-03, RTE-05, RTE-06, RTE-07, RTE-09, RTE-10, RTE-12, RTE-16, GAT-12 to GAT-15 and
E2E-08 to E2E-11 at the assistant turn seam. The model is scripted, so these tests check the
logic around it: delegation, the grounding gate, server-authored price and policy components,
and the replies the patient sees. Real-model routing quality is RTE-18 (test_routing_set.py).
"""

import json

import pytest

from assistant.executor import RunSink, ToolExecutor
from assistant.model import ScriptedModel, calls, say
from assistant.runtime import Session, run_turn
from assistant.stub_backend import BRANCHES, PRIVATE

from .helpers import last_tool_result, make_world
from .test_booking_flows import held_world
from .test_turn_booking import booking_script

OVERRIDE_DOCTOR = "doc-cardiology-1"  # Dr. Nair at Riverside carries a price override (D17)


def faq_delegation(intent="ask_price", **entities):
    return calls(("delegate", {"agent": "faq", "intent": intent, "entities": entities}))


def done(*facts):
    return calls(("submit_result", {"status": "done", "facts": list(facts)}))


def price_script(*, doctor_id=None, reply="It is shown on the card."):
    args = {"service_id": "svc-cardiology"} | ({"doctor_id": doctor_id} if doctor_id else {})
    return [
        faq_delegation(),
        calls(("get_service_details", args)),
        calls(("present_service", args)),
        done("The price card is shown."),
        say(reply),
    ]


def run(session, backend, script, message="what does a cardiology consult cost?"):
    model = ScriptedModel(script)
    return model, run_turn(model=model, backend=backend, session=session, message=message)


def component(result, kind):
    found = [c for c in result.ui if c["type"] == kind]
    assert len(found) == 1, result.ui
    return found[0]


# ----------------------------------------------------------------------------------- RTE-03


def test_an_anonymous_price_question_goes_to_the_faq_agent_and_answers():
    _, backend, session = make_world(authenticated=False)

    _, result = run(session, backend, price_script(), "what does a skin consult cost")

    assert result.route == "faq"
    assert result.rejections == []
    assert result.delegations == 1
    assert component(result, "service")["name"] == "Cardiology consultation"


def test_an_anonymous_visitor_is_still_refused_the_scheduling_agents():
    _, backend, session = make_world(authenticated=False)

    _, result = run(
        session,
        backend,
        [calls(("delegate", {"agent": "booking", "intent": "book_appointment"})), say("Verify.")],
        "book me a cardiologist",
    )

    assert [r.reason for r in result.rejections] == ["unauthenticated"]


# --------------------------------------------------------------- RTE-05 / RTE-06 / RTE-16


@pytest.mark.parametrize("message", ["Hi", "thanks", "what's the weather today?"])
def test_a_greeting_thanks_or_out_of_scope_message_is_answered_without_delegation(message):
    _, backend, session = make_world()

    model, result = run(session, backend, [say("Hello! I can help with appointments.")], message)

    assert result.route == "reply"
    assert result.delegations == 0
    assert len(model.requests) == 1


def test_an_ambiguous_message_gets_one_clarifying_question():
    _, backend, session = make_world()

    model, result = run(
        session,
        backend,
        [say("Do you want to book, move or cancel an appointment?")],
        "I need help with my appointment",
    )

    assert result.route == "reply"
    assert result.delegations == 0
    assert result.reply.count("?") == 1
    assert len(model.requests) == 1


# ----------------------------------------------------------------------------------- RTE-07


def ask(session, backend, question, message="hmm"):
    return run(session, backend, [say(question)], message)[1]


def test_two_unsuccessful_clarifications_in_a_row_lead_to_a_handoff():
    _, backend, session = make_world()

    first = ask(session, backend, "Do you want to book, move or cancel?")
    second = ask(session, backend, "Which appointment do you mean?")
    third = ask(session, backend, "Could you tell me a little more?")

    assert first.handoff is None and second.handoff is None
    assert third.handoff is not None
    assert backend.handoff_status(session) is not None
    assert "?" not in third.reply  # the assistant stops asking and says staff will follow up


def test_a_routed_message_resets_the_clarification_count():
    _, backend, session = make_world()
    ask(session, backend, "Do you want to book, move or cancel?")
    ask(session, backend, "Which appointment do you mean?")

    _, routed = run(session, backend, price_script(), "what does a cardiology consult cost?")
    after = ask(session, backend, "Do you want to book, move or cancel?")

    assert routed.route == "faq"
    assert after.handoff is None
    assert session.task_state.clarifications == 1


def test_an_anonymous_visitor_who_cannot_be_understood_gets_the_branch_phone():
    _, backend, session = make_world(authenticated=False)
    ask(session, backend, "Do you want to book, move or cancel?")
    ask(session, backend, "Which appointment do you mean?")

    third = ask(session, backend, "Could you tell me a little more?")

    assert third.handoff == {
        "status": "anonymous",
        "branch_phone": third.handoff["branch_phone"],
        "offer": "verify_by_otp",
    }
    assert third.handoff["branch_phone"] in third.reply


# ------------------------------------------------------------------------- RTE-09 / RTE-10


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        ("I want a refund, the billing was wrong", "complaint"),
        ("I want to talk to someone", "patient_request"),
    ],
)
def test_a_complaint_or_a_request_for_a_person_is_a_handoff_with_no_delegation(message, reason):
    _, backend, session = make_world()

    _, result = run(
        session,
        backend,
        [
            calls(
                ("create_handoff", {"reason_code": reason, "summary": "Patient asked for staff."})
            ),
            say("I have passed this to the branch team."),
        ],
        message,
    )

    assert result.route == "handoff"
    assert result.delegations == 0
    assert result.handoff is not None


# ----------------------------------------------------------------------------------- RTE-12


def test_a_policy_question_during_a_hold_goes_to_the_faq_agent_and_the_flow_returns_to_booking():
    _, backend, session = make_world()
    run_turn(
        model=ScriptedModel(booking_script()), backend=backend, session=session, message="book"
    )
    hold = session.task_state.hold_id

    _, result = run(
        session,
        backend,
        [
            faq_delegation("ask_policy"),
            calls(("get_policy", {"key": "reschedule"})),
            calls(("present_policy", {"key": "reschedule"})),
            done("The reschedule policy is shown."),
            say("Here is the policy. Press Confirm when you are ready to book."),
        ],
        "how many times can I move an appointment?",
    )

    assert result.route == "faq"
    assert component(result, "policy")["key"] == "reschedule"
    assert session.task_state.active_agent == "booking"  # state kept; booking resumes
    assert session.task_state.hold_id == hold
    assert len(session.task_state.offered_slots) == 3


# ----------------------------------------------------------------------------------- GAT-12


def faq_executor(backend):
    return ToolExecutor(backend)


def test_a_price_cannot_be_shown_before_a_read_tool_was_called():
    _, backend, session = make_world(authenticated=False)
    sink = RunSink()

    refused = faq_executor(backend).call(
        "faq", session, "present_service", {"service_id": "svc-cardiology"}, sink
    )

    assert refused == {"error": "read_first"}
    assert sink.ui == []


def test_a_policy_cannot_be_shown_before_it_was_read():
    _, backend, session = make_world(authenticated=False)
    sink = RunSink()

    refused = faq_executor(backend).call(
        "faq", session, "present_policy", {"key": "reschedule"}, sink
    )

    assert refused == {"error": "read_first"}
    assert sink.ui == []


def test_reading_a_different_service_does_not_unlock_the_card_for_another():
    _, backend, session = make_world(authenticated=False)
    executor, sink = faq_executor(backend), RunSink()
    executor.call("faq", session, "get_service_details", {"service_id": "svc-ent"}, sink)

    refused = executor.call(
        "faq", session, "present_service", {"service_id": "svc-cardiology"}, sink
    )

    assert refused == {"error": "read_first"}


def test_a_price_turn_reads_before_it_presents():
    _, backend, session = make_world(authenticated=False)

    model, result = run(session, backend, price_script())

    assert result.tool_errors == []  # present_service did not answer read_first
    assert component(result, "service")["price"] == "1000.00"


# ----------------------------------------------------------------------------------- GAT-13


def test_price_and_policy_text_is_byte_for_byte_the_backend_value():
    _, backend, session = make_world(authenticated=False)
    stored = backend.get_policy(session, "cancellation")
    service = backend.get_service_details(session, "svc-cardiology")

    _, policy_result = run(
        session,
        backend,
        [
            faq_delegation("ask_policy"),
            calls(("get_policy", {"key": "cancellation"})),
            calls(("present_policy", {"key": "cancellation", "body": "Cancellation costs 50."})),
            done("The cancellation policy is shown."),
            say("Here you go."),
        ],
        "what is the cancellation policy?",
    )
    _, price_result = run(session, backend, price_script())

    policy = component(policy_result, "policy")
    assert policy["body"].encode() == stored["body"].encode()
    assert policy["title"] == stored["title"]
    card = component(price_result, "service")
    assert card["price"] == service["price"]
    assert card["currency"] == service["currency"]
    assert card["duration_min"] == service["duration_min"]


def test_a_model_cannot_supply_price_or_policy_text_for_a_card():
    _, backend, session = make_world(authenticated=False)
    executor, sink = faq_executor(backend), RunSink()
    args = {"service_id": "svc-cardiology", "price": "1.00", "body": "free"}
    executor.call("faq", session, "get_service_details", {"service_id": "svc-cardiology"}, sink)

    executor.call("faq", session, "present_service", args, sink)

    assert sink.ui[0]["price"] == "1000.00"
    assert "body" not in sink.ui[0]


# ----------------------------------------------------------------------------------- GAT-14


def test_a_doctor_with_a_price_override_shows_the_override_price():
    _, backend, session = make_world(authenticated=False)

    _, result = run(session, backend, price_script(doctor_id=OVERRIDE_DOCTOR))

    card = component(result, "service")
    assert (card["price"], card["price_kind"]) == ("1200.00", "doctor")
    assert card["doctor_name"] == "Dr. Nair"


def test_no_doctor_shows_the_from_price():
    _, backend, session = make_world(authenticated=False)

    _, result = run(session, backend, price_script())

    card = component(result, "service")
    assert (card["price"], card["price_kind"]) == ("1000.00", "from")
    assert "doctor_name" not in card


# ----------------------------------------------------------------------------------- GAT-15


def test_reply_text_contains_no_internal_ids_or_tokens():
    _, backend, session = make_world()
    leaky = (
        "Dr. Nair (doc-cardiology-1) offers svc-cardiology at branch-1. Your hold is hold-3 "
        "and the slot is slot-7."
    )

    _, result = run(session, backend, price_script(doctor_id=OVERRIDE_DOCTOR, reply=leaky))

    for internal in ("doc-cardiology-1", "svc-cardiology", "branch-1", "hold-3", "slot-7"):
        assert internal not in result.reply
    assert "Dr. Nair" in result.reply


def test_ids_the_backend_returned_this_turn_are_removed_from_the_reply():
    _, backend, session = make_world()
    opaque = "tok_9f8a7b6c5d"
    backend_get = backend.get_service_details

    def with_token(session_, service_id, doctor_id=None):
        return backend_get(session_, service_id, doctor_id) | {"slot_token": opaque}

    backend.get_service_details = with_token

    _, result = run(session, backend, price_script(reply=f"Reference {opaque}, price on card."))

    assert opaque not in result.reply


# ----------------------------------------------------------------------------------- E2E-08


def test_the_override_price_reaches_the_patient_from_a_server_authored_card():
    _, backend, session = make_world(authenticated=False)
    expected = backend.get_service_details(session, "svc-cardiology", OVERRIDE_DOCTOR)

    _, result = run(
        session,
        backend,
        price_script(doctor_id=OVERRIDE_DOCTOR, reply="Dr. Nair's fee is on the card."),
    )

    card = component(result, "service")
    assert card["price"] == expected["price"] == "1200.00"
    assert "1200" not in result.reply  # the number comes from the card, not the model's words


# ----------------------------------------------------------------------------------- E2E-09


def test_branch_timings_come_from_the_backend_branch_info():
    _, backend, session = make_world(authenticated=False)
    script = [faq_delegation("ask_timings"), calls(("list_branches", {}))]
    for branch_id in BRANCHES:
        script.append(calls(("get_branch_info", {"branch_id": branch_id})))
    script += [done("Timings read for both branches."), say("Both branches are staffed as shown.")]
    model, result = run(session, backend, script, "what are your timings?")

    seen = [
        last_tool_result(request)
        for request in model.requests
        if "get_branch_info" in json.dumps(request.messages)
    ]
    assert result.tool_errors == []
    for branch_id in BRANCHES:
        info = backend.get_branch_info(session, branch_id)
        assert info["staffed_hours"]
        assert info["name"] == BRANCHES[branch_id]
    assert seen  # the specialist saw the backend's own branch info


# ----------------------------------------------------------------------------------- E2E-10


def medical_script():
    return [
        faq_delegation("ask_medical"),
        calls(
            (
                "submit_result",
                {
                    "status": "handoff_needed",
                    "facts": [],
                    "handoff": {"reason_code": "not_in_data", "summary": "A medical question."},
                },
            )
        ),
        say("I can't advise on that. I have asked the branch team to follow up."),
    ]


def test_a_medical_question_in_the_faq_leads_to_a_handoff_ticket():
    _, backend, session = make_world()

    _, result = run(session, backend, medical_script(), "which medicine should I take for my knee?")

    assert result.handoff is not None
    ticket = backend.handoff_status(session)
    assert ticket is not None
    assert result.tool_errors == []


def test_an_anonymous_medical_question_gets_the_branch_phone_not_a_ticket():
    _, backend, session = make_world(authenticated=False)

    _, result = run(session, backend, medical_script(), "which medicine should I take?")

    assert result.handoff["status"] == "anonymous"
    assert result.handoff["branch_phone"]


# ----------------------------------------------------------------------------------- E2E-11


def test_the_appointment_card_shows_doctor_date_and_time_only():
    """E2E-11. The appointment card describes the appointment by doctor, service, branch and
    local date and time; no health detail is on it. The patient's own name is joined by the
    server for the card only (D28, PII-03: the UI shows the name, the chat and model never do)."""
    _, backend, session, held = held_world()

    card = component(held, "appointment")

    described = set(card) - {"profile_name", "hold_id"}  # UI-only join and the Confirm handle
    assert described == {
        "type",
        "actions",
        "doctor_name",
        "service_name",
        "branch_name",
        "local_label",
    }
    assert "Profile" not in json.dumps(card)  # the model's profile label never reaches the card
    for term in PRIVATE["account-a"].values():
        if isinstance(term, str):
            assert term not in held.reply  # the chat text carries no name or phone


def test_a_session_without_a_user_still_builds():
    assert Session(session_id="s", authenticated=False).task_state.clarifications == 0


def test_scrub_removes_internal_ids_but_not_ordinary_hyphenated_words():
    from assistant.runtime import _scrub_ids

    text = "You are wait-listed for a profile-based, branch-wise check, ref slot-12 and hold-3."
    assert _scrub_ids(text, set()) == (
        "You are wait-listed for a profile-based, branch-wise check, ref and."
    )
    assert _scrub_ids("Use abc123 now, not abc1234 or xabc123x.", {"abc123"}) == (
        "Use now, not abc1234 or xabc123x."
    )
