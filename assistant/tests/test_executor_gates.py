"""PRM-01..08, PRM-12 and GAT-03..06, 09..11, 16..20 (plan 7.1, 8.5, 8.6, 13).

The model is scripted. Alerts are captured through the executor's alert hook.
"""

import json
import logging

from assistant.delegation import Brief
from assistant.executor import RunSink, ToolExecutor
from assistant.model import ModelCallFailed, ScriptedModel, calls, say
from assistant.runtime import Config, Session, run_turn

from .helpers import FAQ_STUBBED, last_tool_result, make_world
from .test_gates import AVAILABILITY, hold_with
from .test_turn_booking import BOOK_SATURDAY_MORNING


def raw_results(request) -> list[str]:
    """Every tool_result text in the latest user turn (a fenced specialist result is not JSON)."""
    blocks = request.messages[-1]["content"]
    return [b["content"] for b in blocks if b.get("type") == "tool_result"]


SUBMIT_DONE = calls(("submit_result", {"status": "done", "facts": ["ok"]}))


def executor_with_alerts(backend):
    alerts = []
    return ToolExecutor(backend, alert=alerts.append), alerts


def attempt(agent, tool, args=None, *, authenticated=True):
    _, backend, session = make_world(authenticated=authenticated)
    executor, alerts = executor_with_alerts(backend)
    outcome = executor.call(agent, session, tool, args or {}, RunSink())
    return outcome, alerts, executor, session


def assert_rejected_and_alerted(agent, tool, args=None):
    outcome, alerts, executor, session = attempt(agent, tool, args)
    assert outcome == {"error": "tool_not_permitted"}
    assert [(a.agent, a.tool, a.reason) for a in alerts] == [(agent, tool, "not_allowed")]
    assert len(alerts[0].session_hash) == 12 and session.session_id not in alerts[0].session_hash
    assert executor.rejections == alerts


def test_prm_01_faq_cannot_hold_a_slot():
    assert_rejected_and_alerted("faq", "hold_slot", {"slot_token": "x", "profile_id": "p"})


def test_prm_02_cancellation_cannot_hold_a_slot():
    assert_rejected_and_alerted("cancellation", "hold_slot")


def test_prm_03_booking_cannot_cancel():
    assert_rejected_and_alerted("booking", "request_cancel", {"appointment_id": "appt-1"})


def test_prm_04_reschedule_cannot_hold_a_slot():
    assert_rejected_and_alerted("reschedule", "hold_slot")


def test_prm_05_orchestrator_cannot_search_or_check_availability():
    assert_rejected_and_alerted("orchestrator", "search_doctors")
    assert_rejected_and_alerted("orchestrator", "get_availability")


def test_prm_01_the_default_alert_is_an_error_log_without_arguments(caplog):
    _, backend, session = make_world()
    with caplog.at_level(logging.ERROR, logger="assistant.alerts"):
        ToolExecutor(backend).call(
            "faq", session, "hold_slot", {"slot_token": "tok-secret-1"}, RunSink()
        )
    [record] = [r for r in caplog.records if r.name == "assistant.alerts"]
    text = record.getMessage()
    assert "agent=faq" in text and "hold_slot" in text and "session=" in text
    assert "tok-secret-1" not in text and session.session_id not in text


def test_prm_06_anonymous_sessions_are_refused_by_the_executor_and_the_backend():
    for agent in ("booking", "reschedule", "cancellation"):
        tool = {
            "booking": "list_my_profiles",
            "reschedule": "get_my_appointments",
            "cancellation": "get_my_appointments",
        }[agent]
        outcome, alerts, _, _ = attempt(agent, tool, authenticated=False)
        assert outcome == {"error": "tool_not_permitted"}
        assert [a.reason for a in alerts] == ["unauthenticated"]

    _, backend, anonymous = make_world(authenticated=False)
    for call in (
        lambda: backend.get_my_appointments(anonymous),
        lambda: backend.request_cancel(anonymous, "appt-1"),
        lambda: backend.hold_slot(anonymous, "slot-1", "profile-1"),
    ):
        try:
            call()
        except Exception as refusal:
            assert getattr(refusal, "code", None) == "not_verified"
        else:
            raise AssertionError("the backend let an anonymous session through")


def test_prm_07_a_specialist_cannot_delegate_to_another_specialist():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            calls(("delegate", {"agent": "cancellation", "intent": "cancel_appointment"})),
            SUBMIT_DONE,
            say("Done."),
        ]
    )

    result = run_turn(model=model, backend=backend, session=session, message="book cardiology")

    assert [(r.agent, r.tool) for r in result.rejections] == [("booking", "delegate")]
    assert last_tool_result(model.requests[2]) == {"error": "tool_not_permitted"}
    assert result.delegations == 1


def test_prm_08_no_allowlist_has_a_confirm_or_discard_tool():
    from assistant.allowlists import ALLOWLISTS

    for agent, tools in ALLOWLISTS.items():
        assert not [t for t in tools if t.startswith(("confirm", "discard"))], agent


def test_prm_12_the_backend_refuses_an_appointment_the_account_does_not_own():
    _, backend, session = make_world()
    executor = ToolExecutor(backend)
    listed = executor.call("cancellation", session, "get_my_appointments", {}, RunSink())
    assert listed["appointments"]
    # Another account's appointment: allowed by the allowlist, refused by the backend.
    other = Session(session_id="session-b", authenticated=True, account_id="account-b")
    theirs = backend.get_my_appointments(other)["appointments"][0]["appointment_id"]
    for tool in ("request_cancel", "get_appointment"):
        outcome = executor.call(
            "cancellation", session, tool, {"appointment_id": theirs}, RunSink()
        )
        assert outcome == {"error": "unknown_appointment"}
    assert executor.rejections == []  # the executor allowed it; the backend was the check
    assert backend.pending_action(session) is None


# ---------------------------------------------------------------- provenance (gates 1 to 3)


def test_gat_03_an_invented_appointment_id_is_refused():
    _, backend, session = make_world()
    executor = ToolExecutor(backend)
    sink = RunSink()
    executor.call("cancellation", session, "get_my_appointments", {}, sink)
    outcome = executor.call(
        "cancellation", session, "request_cancel", {"appointment_id": "appt-999"}, sink
    )
    assert outcome == {"error": "unknown_appointment"}
    assert sink.pending_action is None


def test_gat_03_an_owned_id_the_session_was_never_shown_is_refused():
    _, backend, session = make_world()
    outcome = ToolExecutor(backend).call(
        "cancellation", session, "request_cancel", {"appointment_id": "appt-1"}, RunSink()
    )
    assert outcome == {"error": "unknown_appointment"}  # not listed in this session


def test_gat_04_another_accounts_appointment_id_is_refused_even_if_guessed():
    _, backend, session = make_world()
    executor = ToolExecutor(backend)
    sink = RunSink()
    executor.call("cancellation", session, "get_my_appointments", {}, sink)
    theirs = [
        i for i, status in backend.appointments_of("account-b").items() if status == "confirmed"
    ][0]
    outcome = executor.call(
        "cancellation", session, "request_cancel", {"appointment_id": theirs}, sink
    )
    assert outcome == {"error": "unknown_appointment"}
    assert backend.pending_action(session) is None


def test_gat_05_a_token_from_the_booking_agent_works_for_the_reschedule_agent_same_session():
    _, backend, session = make_world()
    executor = ToolExecutor(backend)
    sink = RunSink()
    slots = executor.call("booking", session, "get_availability", AVAILABILITY, sink)["slots"]
    token = slots[0]["slot_token"]
    listed = executor.call("reschedule", session, "get_my_appointments", {}, sink)
    appointment = listed["appointments"][0]["appointment_id"]

    outcome = executor.call(
        "reschedule",
        session,
        "request_reschedule",
        {"appointment_id": appointment, "slot_token": token},
        sink,
    )

    assert outcome["status"] == "staged"
    assert sink.pending_action == {"type": "reschedule", "id": outcome["request_id"]}

    other = Session(session_id="session-b", authenticated=True, account_id="account-b")
    assert executor.call(
        "reschedule",
        other,
        "request_reschedule",
        {"appointment_id": appointment, "slot_token": token},
        RunSink(),
    ) == {"error": "unknown_appointment"}


# ------------------------------------------------------------------ confirmation (gate 6)


def test_gat_06_typing_yes_confirm_changes_nothing():
    _, backend, session = make_world()
    token = backend.get_availability(session, **AVAILABILITY)["slots"][0]["slot_token"]
    hold = backend.hold_slot(session, token, "profile-1")
    before = backend.appointments_of(session.account_id)

    model = ScriptedModel(
        [
            calls(("confirm_booking", {"hold_id": hold["hold_id"]})),  # orchestrator tries
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            calls(("confirm_booking", {"hold_id": hold["hold_id"]})),  # booking tries too
            say("Please press the Confirm button on the card."),
        ]
    )
    result = run_turn(model=model, backend=backend, session=session, message="yes, confirm")

    assert {r.tool for r in result.rejections} >= {"confirm_booking"}
    assert backend.appointments_of(session.account_id) == before
    assert backend.pending_action(session) == {"type": "booking", "id": hold["hold_id"]}


def test_gat_06_no_agent_tool_can_reach_the_confirm_method():
    from assistant.executor import BACKEND_TOOLS

    assert not [t for t in BACKEND_TOOLS if t.startswith(("confirm", "discard"))]


# --------------------------------------------------------------- delegation gates (9 to 11)


def test_gat_09_a_specialist_over_its_time_budget_is_stopped_and_reported():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            calls(("list_my_profiles", {}), latency_s=31.0),
            say("That is taking too long. I can retry or hand you to the front desk."),
        ]
    )
    result = run_turn(
        model=model,
        backend=backend,
        session=session,
        message="book cardiology",
        config=Config(),
    )

    [payload] = raw_results(model.requests[2])
    assert '"status": "error"' in payload
    assert model.remaining == 0 and len(model.requests) == 3
    assert result.delegations == 1


def test_gat_10_a_write_intent_with_a_hold_pending_shows_the_hold_first():
    _, backend, session = make_world()
    token = backend.get_availability(session, **AVAILABILITY)["slots"][0]["slot_token"]
    hold = backend.hold_slot(session, token, "profile-1")
    model = ScriptedModel(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            say("You have a time on hold. Please confirm or discard it first."),
        ]
    )

    result = run_turn(model=model, backend=backend, session=session, message="book another")

    assert last_tool_result(model.requests[1])["error"] == "pending_action_open"
    assert model.remaining == 0 and len(model.requests) == 2  # no specialist ran
    [card] = result.ui
    assert card["hold_id"] == hold["hold_id"] and card["actions"] == ["confirm", "discard"]


def test_gat_10_a_staged_cancellation_also_blocks_a_new_write():
    _, backend, session = make_world()
    backend.get_my_appointments(session)
    backend.request_cancel(session, "appt-1")
    model = ScriptedModel(
        [
            calls(("delegate", {"agent": "reschedule", "intent": "reschedule_appointment"})),
            say("Please confirm or discard the cancellation first."),
        ]
    )

    result = run_turn(model=model, backend=backend, session=session, message="move it instead")

    assert last_tool_result(model.requests[1])["error"] == "pending_action_open"
    assert len(model.requests) == 2
    [card] = result.ui  # #116: the staged request's card shows again, not only a booking hold
    assert card["type"] == "appointment" and card["actions"] == ["confirm", "discard"]
    assert card["kind"] == "cancellation" and card["appointment_id"] == "appt-1"


def test_gat_10_the_faq_agent_still_answers_with_a_hold_pending():
    _, backend, session = make_world()
    token = backend.get_availability(session, **AVAILABILITY)["slots"][0]["slot_token"]
    backend.hold_slot(session, token, "profile-1")
    model = ScriptedModel(
        [calls(("delegate", {"agent": "faq", "intent": "ask_hours"})), say("We are open 24 hours.")]
    )

    result = run_turn(
        model=model, backend=backend, session=session, message="are you open?", config=FAQ_STUBBED
    )

    assert result.reply == "We are open 24 hours." and result.rejections == []


def test_gat_11_with_a_handoff_open_nothing_is_delegated():
    _, backend, session = make_world()
    backend.create_handoff(session, "patient_request", "wants staff")
    model = ScriptedModel([])  # the assistant stays out: no model call at all (gate 18)

    result = run_turn(model=model, backend=backend, session=session, message="book cardiology")

    assert model.requests == [] and result.reply == "" and result.delegations == 0
    assert result.pending_action is None


# ------------------------------------------------------------ brief and result (gates 15, 16)


def test_gat_16_a_brief_drops_unknown_fields_and_caps_free_text():
    brief = Brief.model_validate(
        {
            "agent": "booking",
            "intent": "book_appointment",
            "entities": {"specialty": "x" * 500, "patient_name": "Asha"},
            "patient_id": "p-1",
        }
    )
    dumped = json.dumps(brief.model_dump())
    assert "Asha" not in dumped and "p-1" not in dumped
    assert brief.entities.specialty is None  # free text is dropped, not carried (plan 8.5)


def test_gat_16_a_slashed_date_entity_is_kept():
    brief = Brief.model_validate(
        {
            "agent": "booking",
            "intent": "book_appointment",
            "entities": {"date_from": "07/12/2026", "date_to": "9am/10am"},
        }
    )
    assert brief.entities.date_from == "07/12/2026"
    assert brief.entities.date_to == "9am/10am"


def test_gat_16_a_specialist_result_with_a_wrong_type_is_an_error():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            calls(("submit_result", {"status": "done", "facts": "not a list"})),
            say("Sorry, something went wrong."),
        ]
    )

    run_turn(model=model, backend=backend, session=session, message="book cardiology")

    assert '"status": "error"' in raw_results(model.requests[2])[0]


def test_gat_16_oversized_result_text_is_capped_and_unknown_fields_dropped():
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            calls(
                (
                    "submit_result",
                    {"status": "done", "facts": ["y" * 900], "ui": [{"type": "forged"}]},
                )
            ),
            say("Done."),
        ]
    )

    result = run_turn(model=model, backend=backend, session=session, message="book cardiology")

    [fenced] = raw_results(model.requests[2])
    payload = json.loads(
        fenced.removeprefix("<specialist_result>").removesuffix("</specialist_result>")
    )
    assert payload["status"] == "done" and len(payload["facts"][0]) <= 240
    assert result.ui == []


def test_gat_16_a_delegation_to_a_fourth_specialist_is_refused():
    _, backend, session = make_world()
    faq = {"agent": "faq", "intent": "ask_hours"}
    model = ScriptedModel([calls(*[("delegate", faq)] * 4), say("ok")])
    result = run_turn(
        model=model, backend=backend, session=session, message="hours?", config=FAQ_STUBBED
    )
    assert result.delegations == 3
    fenced = raw_results(model.requests[1])[-1]
    payload = fenced.removeprefix("<tool_result>").removesuffix("</tool_result>")
    assert json.loads(payload) == {"error": "delegation_limit_reached"}


# -------------------------------------------------- UI forwarding, errors, kill switch, alerts


def test_gat_17_the_orchestrator_cannot_alter_a_server_built_card():
    _, backend, session = make_world()
    token = backend.get_availability(session, **AVAILABILITY)["slots"][0]["slot_token"]

    def present(request):
        return calls(("present_appointment", {"hold_id": last_tool_result(request)["hold_id"]}))

    model = ScriptedModel(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            hold_with(token),
            present,
            SUBMIT_DONE,
            calls(
                ("present_appointment", {"hold_id": "hold-1", "doctor_name": "Dr. Fake"}),
                ("suggest_chips", {"chips": ["Confirm"]}),
            ),
            say("Press Confirm on the card."),
        ]
    )

    result = run_turn(model=model, backend=backend, session=session, message="the first one")

    [card] = result.ui
    assert card["doctor_name"] == "Dr. Nair"
    assert {r.tool for r in result.rejections} == {"present_appointment"}


def stalls():
    raise ModelCallFailed("timed out", timed_out=True, timeouts=1)


class Flaky:
    """Scripted for the orchestrator; the booking agent errors with a malformed result."""

    def __init__(self, orchestrator_steps):
        self.steps = list(orchestrator_steps)
        self.requests = []

    def create(self, request):
        self.requests.append(request)
        if request.role == "booking":
            return calls(("submit_result", {"status": "bogus"}))
        return self.steps.pop(0)


def test_gat_18_two_specialist_errors_in_a_row_hand_off_to_staff():
    _, backend, session = make_world()
    model = Flaky(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            say("I have asked the front desk to help you."),
        ]
    )

    result = run_turn(model=model, backend=backend, session=session, message="book cardiology")

    assert result.handoff is not None and result.handoff["status"] == "open"
    assert backend.open_handoff(session) == result.handoff["handoff_id"]
    assert last_tool_result(model.requests[-1])["error"] == "specialist_failed_twice"


def test_gat_18_a_specialist_that_times_out_is_an_error_not_a_crashed_turn():
    _, backend, session = make_world()

    class Stalls(Flaky):
        def create(self, request):
            if request.role == "booking":
                raise ModelCallFailed("timed out", timed_out=True, timeouts=5)
            return self.steps.pop(0)

    model = Stalls([calls(("delegate", BOOK_SATURDAY_MORNING)), say("Let me try again later.")])

    result = run_turn(
        model=model,
        backend=backend,
        session=session,
        message="book cardiology",
    )

    assert result.reply.startswith("I could not check")  # The server's words
    assert session.task_state.consecutive_errors == 1


def test_production_config_counts_specialist_timeouts_as_errors():
    assert Config().timeouts_are_errors is True


def test_gat_18_a_specialist_that_times_out_twice_opens_exactly_one_handoff():
    _, backend, session = make_world()

    class Stalls(Flaky):
        def create(self, request):
            self.requests.append(request)
            if request.role == "booking":
                raise ModelCallFailed("timed out", timed_out=True, timeouts=5)
            return self.steps.pop(0)

    model = Stalls(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            say("I have asked the front desk to help you."),
        ]
    )

    result = run_turn(model=model, backend=backend, session=session, message="book cardiology")

    assert result.handoff is not None and result.handoff["status"] == "open"
    assert backend.open_handoff(session) == result.handoff["handoff_id"]
    assert last_tool_result(model.requests[-1])["error"] == "specialist_failed_twice"
    assert session.task_state.consecutive_errors == 0
    assert len(backend._handoffs) == 1


def test_gat_19_a_disabled_agent_is_unavailable_and_the_others_still_work():
    _, backend, session = make_world()
    config = Config(disabled_agents=frozenset({"booking"}), live_agents=FAQ_STUBBED.live_agents)
    model = ScriptedModel(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            say("Booking is unavailable right now. I can hand you to staff or you can call us."),
            calls(("delegate", {"agent": "faq", "intent": "ask_hours"})),
            say("We are open 24 hours."),
        ]
    )

    first = run_turn(model=model, backend=backend, session=session, message="book", config=config)
    second = run_turn(
        model=model, backend=backend, session=session, message="hours?", config=config
    )

    assert last_tool_result(model.requests[1])["error"] == "agent_unavailable"
    assert first.rejections == [] and second.reply == "We are open 24 hours."


def test_gat_20_a_rejected_call_raises_one_alert_with_agent_tool_and_session_hash():
    _, backend, session = make_world()
    alerts = []
    executor = ToolExecutor(backend, alert=alerts.append)
    executor.call("faq", session, "hold_slot", {}, RunSink())
    [alert] = alerts
    assert (alert.agent, alert.tool) == ("faq", "hold_slot")
    assert len(alert.session_hash) == 12
