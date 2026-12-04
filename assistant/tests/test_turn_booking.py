"""The assistant turn seam: a patient message in, a reply and server-validated UI out.

The model is scripted, so these tests check the logic around it: routing contract,
delegation, the tool executor and what the patient is shown. Real-model quality is measured
separately by the spike run (``python -m assistant.spike``).
"""

from assistant.model import ScriptedModel, calls, say
from assistant.runtime import run_turn

from .helpers import last_tool_result, make_world

BOOK_SATURDAY_MORNING = {
    "agent": "booking",
    "intent": "book_appointment",
    "entities": {
        "specialty": "Cardiology",
        "profile": "self",
        "branch": "Riverside",
        "date_from": "2026-12-05",
        "date_to": "2026-12-05",
        "time_of_day": "morning",
    },
}


def booking_script():
    """Orchestrator delegates; the Booking Agent searches and shows slots; orchestrator replies."""

    def search_availability(request):
        doctors = last_tool_result(request)["doctors"]
        return calls(
            (
                "get_availability",
                {
                    "branch_id": "branch-1",
                    "service_id": "svc-cardiology",
                    "doctor_id": doctors[0]["doctor_id"],
                    "date_from": "2026-12-05",
                    "date_to": "2026-12-05",
                    "time_of_day": "morning",
                },
            )
        )

    def show_slots(request):
        tokens = [slot["slot_token"] for slot in last_tool_result(request)["slots"]]
        return calls(("present_slots", {"slot_tokens": tokens[:3]}))

    return [
        calls(("delegate", BOOK_SATURDAY_MORNING)),
        calls(("list_my_profiles", {})),
        calls(("search_services", {"query": "cardiology"})),
        calls(("search_doctors", {"branch_id": "branch-1", "specialty": "Cardiology"})),
        search_availability,
        show_slots,
        calls(
            (
                "submit_result",
                {"status": "done", "facts": ["Morning cardiology times found for Saturday."]},
            )
        ),
        say("Here are the morning cardiology times for Saturday 5 December 2026."),
    ]


def test_booking_request_routes_to_booking_agent_and_shows_server_filled_slots():
    _, backend, session = make_world()
    model = ScriptedModel(booking_script())

    result = run_turn(
        model=model,
        backend=backend,
        session=session,
        message="I want to see a cardiologist Saturday morning",
    )

    assert result.route == "booking"
    assert result.reply == "Here are the morning cardiology times for Saturday 5 December 2026."
    [slots] = result.ui
    assert slots["type"] == "slots"
    assert len(slots["slots"]) == 3
    for slot in slots["slots"]:
        assert slot["slot_token"]
        assert slot["doctor_name"].startswith("Dr. ")
        # The server states the full date and the branch timezone (overnight shifts cross dates).
        assert "Saturday 5 December 2026" in slot["local_label"]
        assert "IST" in slot["local_label"]
    assert result.pending_action is None
    assert result.rejections == []
