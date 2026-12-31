"""Tool definitions shown to the models. Only tools in an agent's allowlist are offered.

Host-only actions (confirm, discard) have no definition here, so no agent can be shown them.
"""

from __future__ import annotations

from typing import Any

from .allowlists import ALLOWLISTS
from .stub_handoffs import REASON_CODES

STR = {"type": "string"}

# Every code is listed and explained: given free text, a model invents codes the backend
# refuses, or takes "urgent" because the rules name no other.
REASON_CODE = {
    "type": "string",
    "enum": sorted(REASON_CODES),
    "description": (
        "urgent: the patient describes symptoms, an injury or an emergency, never a choice of "
        "branch, doctor, date or time. patient_request: asks for a person. complaint: "
        "complaint, refund, billing or rule override. distress: distressed or abusive. "
        "not_in_data: the answer is not in clinic data. repeated_failure: two failed attempts. "
        "agent_error: a tool or agent failed."
    ),
}


def _tool(name: str, description: str, properties: dict[str, Any], required: list[str]):
    return {
        "name": name,
        "description": description,
        "input_schema": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
    }


ENTITIES = {
    "type": "object",
    "description": "Only values the patient stated in this message. Never invent values.",
    "properties": {
        "branch": STR,
        "specialty": STR,
        "service": STR,
        "doctor": STR,
        "profile": {"type": "string", "description": "Profile label or relation, e.g. child"},
        "date_from": {"type": "string", "description": "YYYY-MM-DD"},
        "date_to": {"type": "string", "description": "YYYY-MM-DD"},
        "time_of_day": {"type": "string", "enum": ["morning", "afternoon", "evening", "night"]},
        "slot_choice": {"type": "string", "description": 'Which offered time, e.g. "second"'},
    },
    "additionalProperties": False,
}

TOOL_SCHEMAS: dict[str, dict[str, Any]] = {
    t["name"]: t
    for t in [
        _tool(
            "delegate",
            "Hand the patient's request to one specialist agent.",
            {
                "agent": {
                    "type": "string",
                    "enum": ["booking", "reschedule", "cancellation", "faq"],
                },
                "intent": {"type": "string", "description": "Short label, e.g. book_appointment"},
                "entities": ENTITIES,
            },
            ["agent", "intent"],
        ),
        _tool(
            "create_handoff",
            "Pass the patient to clinic staff. Use a short neutral summary with no health detail.",
            {"reason_code": REASON_CODE, "summary": STR, "priority": {"type": "string"}},
            ["reason_code", "summary"],
        ),
        _tool("list_branches", "List the clinic branches.", {}, []),
        _tool(
            "search_services",
            "Find services by name or specialty.",
            {"query": STR, "specialty": STR},
            ["query"],
        ),
        _tool(
            "get_service_details",
            "Price, duration and preparation for a service.",
            {"service_id": STR, "doctor_id": STR},
            ["service_id"],
        ),
        _tool(
            "search_doctors",
            "Find doctors at a branch.",
            {"branch_id": STR, "specialty": STR, "service_id": STR, "name": STR},
            ["branch_id"],
        ),
        _tool("get_doctor", "One doctor's details.", {"doctor_id": STR}, ["doctor_id"]),
        _tool(
            "get_availability",
            "Open times as slot tokens. Only tokens from this tool can be held.",
            {
                "branch_id": STR,
                "service_id": STR,
                "doctor_id": STR,
                "date_from": {"type": "string", "description": "YYYY-MM-DD"},
                "date_to": {"type": "string", "description": "YYYY-MM-DD"},
                "time_of_day": {
                    "type": "string",
                    "enum": ["morning", "afternoon", "evening", "night"],
                },
            },
            ["branch_id", "service_id", "date_from", "date_to"],
        ),
        _tool("list_my_profiles", "The patient's profiles, as labels.", {}, []),
        _tool(
            "hold_slot",
            "Hold one offered time for a profile. The patient must still press Confirm.",
            {"slot_token": STR, "profile_id": STR},
            ["slot_token", "profile_id"],
        ),
        _tool("release_hold", "Release a hold.", {"hold_id": STR}, ["hold_id"]),
        _tool(
            "join_waitlist",
            "Add the patient to the waitlist for a window with no open times, when the result "
            "offers it.",
            {
                "branch_id": STR,
                "service_id": STR,
                "date_from": {"type": "string", "description": "YYYY-MM-DD"},
                "date_to": {"type": "string", "description": "YYYY-MM-DD"},
            },
            ["branch_id", "service_id", "date_from", "date_to"],
        ),
        _tool(
            "get_my_appointments",
            "The patient's appointments. Only IDs from this tool can be changed or cancelled.",
            {"status": STR},
            [],
        ),
        _tool(
            "get_appointment",
            "One of the patient's appointments.",
            {"appointment_id": STR},
            ["appointment_id"],
        ),
        _tool("get_policy", "Server-authored policy text for a key.", {"key": STR}, ["key"]),
        _tool(
            "get_branch_info",
            "Hours, address and phone of a branch.",
            {"branch_id": STR},
            ["branch_id"],
        ),
        _tool(
            "request_cancel",
            "Stage the cancellation of a listed appointment. The patient must still press Confirm.",
            {"appointment_id": STR},
            ["appointment_id"],
        ),
        _tool(
            "request_reschedule",
            "Stage moving a listed appointment to an offered time. The patient must press Confirm.",
            {"appointment_id": STR, "slot_token": STR},
            ["appointment_id", "slot_token"],
        ),
        _tool(
            "present_slots",
            "Show offered times to the patient as cards. Pass slot tokens only.",
            {"slot_tokens": {"type": "array", "items": STR, "maxItems": 6}},
            ["slot_tokens"],
        ),
        _tool(
            "present_service",
            "Show a service card: its name, duration and price. Read the service first. The "
            "server fills in the price; never type one.",
            {"service_id": STR, "doctor_id": STR},
            ["service_id"],
        ),
        _tool(
            "present_policy",
            "Show a policy card with the server's exact wording. Read the policy first.",
            {"key": STR},
            ["key"],
        ),
        _tool(
            "present_appointment",
            "Show the held or staged appointment with its Confirm button. Pass the hold id from "
            "hold_slot, or the request id from request_cancel or request_reschedule, only.",
            {"hold_id": STR, "request_id": STR},
            [],
        ),
    ]
}

# The delegation contract's result channel. It is the runner's own output format, not a
# backend or presentation tool, so it is not in the allowlist table.
SUBMIT_RESULT = _tool(
    "submit_result",
    "Finish: report your result to the orchestrator. Call this exactly once, last.",
    {
        "status": {"type": "string", "enum": ["done", "needs_input", "handoff_needed", "error"]},
        "facts": {"type": "array", "items": STR, "maxItems": 8},
        "question": {"type": "string", "description": "What to ask the patient (needs_input)"},
        "handoff": {
            "type": "object",
            "properties": {"reason_code": REASON_CODE, "summary": STR},
            "required": ["reason_code", "summary"],
            "additionalProperties": False,
        },
    },
    ["status"],
)


def tools_from(allowed: frozenset[str]) -> list[dict[str, Any]]:
    """The tools shown for an allowlist, limited to tools that exist in the spike."""
    return [TOOL_SCHEMAS[name] for name in sorted(allowed) if name in TOOL_SCHEMAS]


def tools_for(agent: str) -> list[dict[str, Any]]:
    return tools_from(ALLOWLISTS[agent])
