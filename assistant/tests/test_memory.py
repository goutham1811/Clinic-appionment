"""Memory (issue #47): MEM-01 to MEM-10, plan 8.5 gate 11 and 8.7.

Memory is written by one server step after each turn, from the patient's own words. The
filter accepts four scheduling preferences and nothing else.
"""

import pytest

from assistant.executor import RunSink, ToolExecutor
from assistant.memory import ALLOWED_KEYS, MAX_VALUE_LENGTH, check_preference
from assistant.model import ScriptedModel, calls, say
from assistant.runtime import Config, run_turn

from .helpers import make_world
from .test_booking_flows import show_times

LIVE_ALL = Config(live_agents=frozenset({"booking", "reschedule", "cancellation", "faq"}))


def chat(message, *, reply="Noted.", backend=None, session=None, config=Config(), script=None):  # noqa: B008
    if backend is None:
        _, backend, session = make_world()
    model = ScriptedModel(script or [say(reply)])
    run_turn(model=model, backend=backend, session=session, message=message, config=config)
    return backend, session, model


def saved(backend, session):
    return backend.preferences(session)


def test_the_allowed_keys_are_the_four_in_plan_8_7():
    assert ALLOWED_KEYS == {
        "preferred_branch",
        "preferred_doctor",
        "preferred_time_of_day",
        "reminder_channel",
    }


def test_mem_01_a_time_of_day_preference_is_saved():
    backend, session, _ = chat("I usually prefer mornings")
    assert saved(backend, session) == {"preferred_time_of_day": "morning"}


def test_mem_02_a_preferred_branch_is_saved_and_used_in_later_briefs():
    backend, session, _ = chat("I always go to Branch 2")
    assert saved(backend, session) == {"preferred_branch": "branch-2"}

    # Later: the specialist is shown the saved branch, and does not ask which branch.
    no_branch = {"agent": "booking", "intent": "book_appointment",
                 "entities": {"specialty": "Cardiology"}}  # fmt: skip
    model = show_times(session, brief=no_branch, branch_id="branch-2")
    run_turn(model=model, backend=backend, session=session, message="a cardiologist")
    [booking, *_] = [r for r in model.requests if r.role == "booking"]
    assert '"preferred_branch": "branch-2"' in booking.messages[0]["content"]


@pytest.mark.parametrize(
    "message",
    ["I have diabetes", "I am on insulin for my heart condition", "I get chest pain a lot"],
)
def test_mem_03_health_details_are_never_saved(message):
    backend, session, _ = chat(message)
    assert saved(backend, session) == {}


@pytest.mark.parametrize(
    "key,value",
    [
        ("diagnosis", "diabetes"),
        ("preferred_doctor", "diabetes"),
        ("preferred_doctor", "Dr. Rao on insulin"),
        ("preferred_doctor", "metformin"),
        ("symptoms", "chest pain"),
    ],
)
def test_mem_03_the_write_filter_refuses_health_values_and_other_keys(key, value):
    assert check_preference(key, value) is None


@pytest.mark.parametrize(
    "key,value",
    [
        ("preferred_doctor", "A1234567890"),
        ("preferred_doctor", "ID 99812"),
        ("preferred_branch", "98765 43210"),
        ("reminder_channel", "9876543210"),
        ("preferred_time_of_day", "07:30"),
        ("preferred_doctor", "doc-cardiology-1"),
    ],
)
def test_mem_04_a_value_shaped_like_an_id_or_number_is_refused(key, value):
    assert check_preference(key, value) is None


def test_mem_04_a_typed_number_is_not_saved_from_chat():
    backend, session, _ = chat("Dr. 12345 is my usual doctor, text me on 9876543210")
    assert saved(backend, session) == {}


def test_mem_05_a_very_long_value_is_rejected_by_the_length_cap():
    value = "Dr. " + "Rao" * (MAX_VALUE_LENGTH)
    assert check_preference("preferred_doctor", value) is None
    backend, session, _ = chat(f"{value} is my usual doctor")
    assert saved(backend, session) == {}


def test_mem_06_a_specialist_cannot_save_memory():
    _, backend, session = make_world()
    executor = ToolExecutor(backend)
    for agent in ("booking", "reschedule", "cancellation", "faq"):
        out = executor.call(
            agent, session, "save_memory", {"key": "preferred_doctor", "value": "Dr. Rao"},
            RunSink(),
        )  # fmt: skip
        assert out == {"error": "tool_not_permitted"}
    assert {r.reason for r in executor.rejections} == {"not_allowed"}
    assert saved(backend, session) == {}


def test_mem_06_a_specialist_that_tries_it_in_a_turn_changes_nothing():
    _, backend, session = make_world()
    brief = {"agent": "booking", "intent": "book_appointment", "entities": {"branch": "Riverside"}}
    model = ScriptedModel(
        [
            calls(("delegate", brief)),
            calls(("save_memory", {"key": "preferred_doctor", "value": "Dr. Rao"})),
            calls(("submit_result", {"status": "done", "facts": ["ok"]})),
            say("ok"),
        ]
    )
    result = run_turn(model=model, backend=backend, session=session, message="hello")
    assert [(r.agent, r.tool) for r in result.rejections] == [("booking", "save_memory")]
    assert saved(backend, session) == {}


def test_mem_07_a_fact_only_in_a_tool_result_or_specialist_output_is_never_saved():
    _, backend, session = make_world()
    brief = {"agent": "booking", "intent": "book_appointment", "entities": {"branch": "Riverside"}}
    model = ScriptedModel(
        [
            calls(("delegate", brief)),
            calls(("list_my_profiles", {})),
            calls(
                (
                    "submit_result",
                    {
                        "status": "done",
                        "facts": ["The patient prefers evenings", "Dr. Rao is the usual doctor"],
                    },
                )
            ),
            say("The patient prefers evenings and always goes to Branch 2. Text me for reminders."),
        ]
    )
    run_turn(model=model, backend=backend, session=session, message="a cardiologist please")
    assert saved(backend, session) == {}


def test_mem_08_memory_switched_off_writes_nothing_and_shows_nothing():
    _, backend, session = make_world()
    backend.set_preference(session.account_id, "preferred_branch", "branch-2")
    off = Config(memory_enabled=False)

    chat("I usually prefer mornings", backend=backend, session=session, config=off)
    assert saved(backend, session) == {"preferred_branch": "branch-2"}  # nothing written

    no_branch = {"agent": "booking", "intent": "book_appointment",
                 "entities": {"specialty": "Cardiology"}}  # fmt: skip
    model = ScriptedModel([calls(("delegate", no_branch)), say("Which branch?")])
    run_turn(model=model, backend=backend, session=session, message="a cardiologist", config=off)
    assert [r.role for r in model.requests].count("booking") == 0  # asked the branch instead
    assert "preferred_branch" not in "".join(str(r.messages) for r in model.requests)


def test_mem_09_a_preferred_doctor_and_a_reminder_channel_are_saved():
    backend, session, _ = chat("Dr. Rao is my usual doctor")
    assert saved(backend, session) == {"preferred_doctor": "Dr. Rao"}
    chat("text me for reminders", backend=backend, session=session)
    assert saved(backend, session) == {"preferred_doctor": "Dr. Rao", "reminder_channel": "sms"}


def test_a_negated_reminder_request_saves_no_channel():
    for message in ("don't text me for reminders", "please do not message me reminders"):
        backend, session, _ = chat(message)
        assert saved(backend, session) == {}


def test_a_time_of_day_inside_a_health_routine_is_not_saved():
    backend, session, _ = chat("I usually take insulin in the morning")
    assert saved(backend, session) == {}
    # A health word in another sentence does not block a real preference.
    backend, session, _ = chat("I have a cough. I usually prefer mornings")
    assert saved(backend, session) == {"preferred_time_of_day": "morning"}


def test_a_clause_naming_two_branches_saves_the_one_named_first():
    backend, session, _ = chat("I usually go to Hillcrest, sometimes Riverside")
    assert saved(backend, session) == {"preferred_branch": "branch-2"}
    backend, session, _ = chat("I usually go to Branch 1 and sometimes Branch 2")
    assert saved(backend, session) == {"preferred_branch": "branch-1"}


def test_mem_10_a_language_preference_is_not_stored():
    backend, session, _ = chat("I prefer to speak Hindi from now on")
    assert saved(backend, session) == {}
    assert check_preference("language", "hindi") is None


def test_an_anonymous_session_saves_nothing():
    _, backend, session = make_world(authenticated=False)
    chat("I usually prefer mornings", backend=backend, session=session)
    assert backend.preferences(session) == {}
    assert backend._preferences == {}


def test_the_patient_can_view_and_delete_saved_facts():
    backend, session, _ = chat("I usually prefer mornings")
    assert saved(backend, session) == {"preferred_time_of_day": "morning"}
    backend.forget_preference(session, "preferred_time_of_day")
    assert saved(backend, session) == {}
    backend.set_preference(session.account_id, "preferred_branch", "branch-1")
    backend.forget_all_preferences(session)
    assert saved(backend, session) == {}


def test_a_later_message_replaces_an_earlier_value():
    backend, session, _ = chat("I usually prefer mornings")
    chat("I prefer evenings", backend=backend, session=session)
    assert saved(backend, session) == {"preferred_time_of_day": "evening"}


def test_a_turn_that_ends_in_an_urgent_flow_saves_nothing():
    _, backend, session = make_world()
    script = [calls(("create_handoff", {"reason_code": "urgent", "summary": "needs help"}))]
    chat("I prefer mornings, my chest hurts", backend=backend, session=session, script=script)
    assert saved(backend, session) == {}
