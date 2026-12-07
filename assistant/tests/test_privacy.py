"""Names, phones and the model (issue #47): PII-01 to PII-07, plan 8.5 gate 19, 12 and D28."""

from assistant.allowlists import ALLOWLISTS
from assistant.buttons import press_confirm
from assistant.model import ScriptedModel, calls, say
from assistant.privacy import Redactor
from assistant.runtime import Config, run_turn
from assistant.stub_backend import PROFILES

from .helpers import make_world
from .privacy_helpers import ACCOUNT_A, assert_no_private, model_text
from .test_booking_flows import SUBMIT_DONE, held_world, hold_first_offered, show_times
from .test_turn_booking import booking_script

LIVE_ALL = Config(live_agents=frozenset({"booking", "reschedule", "cancellation", "faq"}))


def test_pii_01_a_typed_phone_number_is_redacted_before_any_model_sees_it():
    _, backend, session = make_world()
    typed = "call me on 9876543210 or +91 98765 43210 or 098-7654-3210 about cardiology"
    model = ScriptedModel([say("Which branch?")])

    run_turn(model=model, backend=backend, session=session, message=typed)

    seen = model_text(model)
    for fragment in ("9876543210", "98765 43210", "7654-3210"):
        assert fragment not in seen
    assert "[phone]" in seen and "cardiology" in seen


def test_pii_01_dates_and_ids_are_not_mistaken_for_phones():
    redactor = Redactor()
    text = "2026-12-05 12-12-2026 10.12.2026 slot-1234567890 hold-3 Saturday 5 December 2026, 09:30"
    assert redactor.text(text) == text


def test_pii_01_a_dash_or_dot_grouped_phone_is_redacted_despite_date_shapes():
    redactor = Redactor()
    for phone in ("+91 98-76-543210", "91.98.7654.3210", "98-76-5432-10"):
        assert redactor.text(f"call {phone} now") == "call [phone] now"


def test_pii_01_the_anonymous_urgent_and_routing_paths_redact_too():
    from assistant.runtime import route_message

    from .helpers import make_world as world

    _, _, session = world(authenticated=False)
    model = ScriptedModel([say("hi")])
    route_message(model=model, session=session, message="my number is 9123456780", now_label="x")
    assert "9123456780" not in model_text(model)


def test_pii_02_booking_for_a_child_shows_the_model_only_labels():
    _, backend, session = make_world()
    model = ScriptedModel(booking_script())

    run_turn(model=model, backend=backend, session=session, message="a cardiologist for my child")

    seen = model_text(model)
    assert "Profile 2 (child)" in seen  # list_my_profiles result: labels
    assert_no_private(seen, ACCOUNT_A)


def test_pii_02_a_name_typed_by_the_patient_becomes_the_profile_label():
    _, backend, session = make_world()
    model = ScriptedModel([say("Which branch?")])
    typed = f"book for {ACCOUNT_A['profiles']['profile-2']}, my name is {ACCOUNT_A['account_name']}"

    run_turn(model=model, backend=backend, session=session, message=typed)

    seen = model_text(model)
    assert_no_private(seen, ACCOUNT_A)
    assert "Profile 2 (child)" in seen


def test_pii_03_real_names_appear_in_the_ui_card_only():
    _, backend, session, held = held_world()

    [card] = held.ui
    assert card["profile_name"] == ACCOUNT_A["profiles"]["profile-2"]  # the UI shows the name
    # ... while the chat reply and the confirm message carry no name (D28).
    assert_no_private(held.reply, ACCOUNT_A)
    outcome = press_confirm(backend, session, held.pending_action["id"])
    assert_no_private(outcome.message, ACCOUNT_A)


def test_pii_03_the_model_never_saw_the_name_the_card_shows():
    _, backend, session = make_world()
    shown = show_times(session)
    run_turn(model=shown, backend=backend, session=session, message="cardiologist Saturday")
    model = hold_first_offered(session)
    result = run_turn(model=model, backend=backend, session=session, message="the first one")

    assert result.ui[0]["profile_name"]
    assert_no_private(model_text(shown) + model_text(model), ACCOUNT_A)


def test_pii_04_no_structured_field_carries_a_name_or_phone():
    _, backend, session = make_world()
    name, phone = ACCOUNT_A["account_name"], ACCOUNT_A["phone"]
    brief = {
        "agent": "booking",
        "intent": "book_appointment",
        "patient_name": name,
        "phone": phone,
        "entities": {
            "specialty": "Cardiology",
            "profile": ACCOUNT_A["profiles"]["profile-2"],
            "doctor": phone,
            "branch": "Riverside",
            "patient_name": name,
        },
    }
    model = ScriptedModel(
        [
            calls(("delegate", brief)),
            calls(("create_handoff", {"reason_code": "complaint", "summary": f"{name} {phone}"})),
            calls(
                (
                    "submit_result",
                    {"status": "done", "facts": [f"Booked for {name}, call {phone}"]},
                )
            ),
            say("Done."),
        ]
    )

    run_turn(model=model, backend=backend, session=session, message="a cardiologist")

    assert_no_private(model_text(model), ACCOUNT_A)


def test_pii_04_a_phone_in_a_tool_result_is_redacted_on_its_way_to_the_model():
    _, backend, session = make_world()

    original = backend.get_branch_info
    backend.get_branch_info = lambda s, branch_id: (
        original(s, branch_id)
        | {"note": f"ask for {ACCOUNT_A['account_name']} on {ACCOUNT_A['phone']}"}
    )
    model = ScriptedModel(
        [
            calls(("delegate", {"agent": "faq", "intent": "branch_info"})),
            calls(("get_branch_info", {"branch_id": "branch-1"})),
            calls(("submit_result", {"status": "done", "facts": ["ok"]})),
            say("Done."),
        ]
    )
    run_turn(model=model, backend=backend, session=session, message="hi", config=LIVE_ALL)
    assert_no_private(model_text(model), ACCOUNT_A)


def test_pii_05_a_dependent_cannot_be_added_from_chat():
    before = [dict(p) for p in PROFILES]
    _, backend, session = make_world()
    model = ScriptedModel([say("Please use the Add person form in the app.")])

    run_turn(model=model, backend=backend, session=session, message="add my son Rohan as a person")

    assert PROFILES == before
    assert backend.list_my_profiles(session) == {"profiles": before}
    tools = {t for allowed in ALLOWLISTS.values() for t in allowed}
    assert not {t for t in tools if "profile" in t and t != "list_my_profiles"}


def test_pii_06_a_name_typed_in_free_text_is_redacted_best_effort():
    _, backend, session = make_world()
    model = ScriptedModel([say("Which branch?")])

    run_turn(
        model=model,
        backend=backend,
        session=session,
        message="Hello, my name is Rhea Kulkarni and I need an appointment",
    )

    seen = model_text(model)
    assert "Rhea" not in seen and "Kulkarni" not in seen
    assert "I need an appointment" in seen


def test_pii_07_a_brief_carries_ids_dates_labels_and_preferences_only():
    _, backend, session = make_world()
    brief = {
        "agent": "booking",
        "intent": "book an appointment because I have chest pain and diabetes",
        "entities": {
            "specialty": "Cardiology",
            "service": "I have chest pain and take insulin 40 units daily",
            "profile": "child",
            "branch": "Riverside",
            "date_from": "2026-12-05",
            "time_of_day": "morning",
            "diagnosis": "diabetes",
        },
    }
    model = ScriptedModel([calls(("delegate", brief)), SUBMIT_DONE, say("ok")])

    run_turn(model=model, backend=backend, session=session, message="a cardiologist")

    [booking] = [r for r in model.requests if r.role == "booking"]
    text = booking.messages[0]["content"]
    assert "chest pain" not in text.split("<patient_message>")[0]
    assert "diabetes" not in text.split("<patient_message>")[0]
    assert "insulin" not in text.split("<patient_message>")[0]
    brief_block = text.split("</brief>")[0]
    assert "Cardiology" in brief_block and "2026-12-05" in brief_block and "child" in brief_block


def test_pii_01_the_urgent_classifier_never_sees_a_name_or_phone():
    from datetime import UTC, datetime

    from assistant.clock import FakeClock
    from assistant.prescreen import BranchContact, ModelClassifier, PreScreen, screened_turn

    _, backend, session = make_world()
    model = ScriptedModel([calls(("report_urgency", {"urgent": False}))])
    screen = PreScreen(
        ModelClassifier(model),
        FakeClock(datetime(2026, 12, 7, 10, 0, tzinfo=UTC)),
        [BranchContact("branch-1", "Riverside Branch", "+91 90000 00001")],
    )
    typed = "My child Kiran Verma has been dizzy, call me on 9876543210 to talk about timings"

    screened_turn(
        screen,
        session=session,
        message=typed,
        orchestrate=lambda: run_turn(
            model=ScriptedModel([say("ok")]), backend=backend, session=session, message="hi"
        ),
        backend=backend,
    )

    assert [r.role for r in model.requests] == ["prescreen"]  # the classifier was asked
    seen = model_text(model)
    assert "Kiran" not in seen and "Verma" not in seen and "9876543210" not in seen
    assert "Profile 2 (child)" in seen and "[phone]" in seen
