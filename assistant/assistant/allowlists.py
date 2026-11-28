"""Per-agent tool allowlists: plan section 7.1, and the only place permissions are decided.

Adding a tool to an agent means changing this table, a review, and a permission test.
``tests/test_allowlists.py`` compares this table with the table in ``docs/plan.md``.
Host-only actions (confirm, discard) are in no agent's list.
"""

ORCHESTRATOR = "orchestrator"
BOOKING = "booking"
RESCHEDULE = "reschedule"
CANCELLATION = "cancellation"
FAQ = "faq"

ALLOWLISTS: dict[str, frozenset[str]] = {
    ORCHESTRATOR: frozenset(
        {"create_handoff", "save_memory", "delegate", "present_handoff_status", "suggest_chips"}
    ),
    BOOKING: frozenset(
        {
            "list_branches",
            "search_services",
            "get_service_details",
            "search_doctors",
            "get_doctor",
            "get_availability",
            "list_my_profiles",
            "hold_slot",
            "release_hold",
            "join_waitlist",
            "create_handoff",
            "present_slots",
            "present_appointment",
        }
    ),
    RESCHEDULE: frozenset(
        {
            "get_doctor",
            "get_availability",
            "get_my_appointments",
            "get_appointment",
            "get_policy",
            "request_reschedule",
            "create_handoff",
            "present_slots",
            "present_appointment",
            "present_policy",
        }
    ),
    CANCELLATION: frozenset(
        {
            "get_my_appointments",
            "get_appointment",
            "get_policy",
            "request_cancel",
            "create_handoff",
            "present_appointment",
            "present_policy",
        }
    ),
    FAQ: frozenset(
        {
            "list_branches",
            "search_services",
            "get_service_details",
            "search_doctors",
            "get_doctor",
            "get_policy",
            "get_branch_info",
            "create_handoff",
            "present_service",
            "present_policy",
        }
    ),
}

# Anonymous sessions may use only the Orchestrator and FAQ columns (plan 7.1, D6).
ANONYMOUS_AGENTS = frozenset({ORCHESTRATOR, FAQ})
