# Tool permissions

The tool executor (`assistant/assistant/executor.py`) enforces this table, copied from
`docs/plan.md` section 7.1, which stays the source of truth. A call outside an agent's column is
rejected, logged and alerted (agent, tool and hashed session only). The executor also rejects any
scheduling-agent call from an unauthenticated session, and the backend re-checks ownership and
authentication on every call.

`assistant/assistant/allowlists.py` must match this table row for row;
`assistant/tests/test_permissions_table.py` fails if they differ.

| Method or tool | Orchestrator | Booking | Reschedule | Cancellation | FAQ |
|---|---|---|---|---|---|
| `list_branches` | – | ✓ | – | – | ✓ |
| `search_services` | – | ✓ | – | – | ✓ |
| `get_service_details` | – | ✓ | – | – | ✓ |
| `search_doctors` | – | ✓ | – | – | ✓ |
| `get_doctor` | – | ✓ | ✓ | – | ✓ |
| `get_availability` | – | ✓ | ✓ | – | – |
| `list_my_profiles` | – | ✓ | – | – | – |
| `get_my_appointments` | – | – | ✓ | ✓ | – |
| `get_appointment` | – | – | ✓ | ✓ | – |
| `get_policy` | – | – | ✓ | ✓ | ✓ |
| `get_branch_info` | – | – | – | – | ✓ |
| `hold_slot`, `release_hold` | – | ✓ | – | – | – |
| `join_waitlist` | – | ✓ | – | – | – |
| `request_reschedule` | – | – | ✓ | – | – |
| `request_cancel` | – | – | – | ✓ | – |
| `create_handoff` (shared) | ✓ | ✓ | ✓ | ✓ | ✓ |
| `save_memory` | ✓ | – | – | – | – |
| `delegate` | ✓ | – | – | – | – |
| `present_slots` | – | ✓ | ✓ | – | – |
| `present_appointment` | – | ✓ | ✓ | ✓ | – |
| `present_service` | – | – | – | – | ✓ |
| `present_policy` | – | – | ✓ | ✓ | ✓ |
| `present_handoff_status` | ✓ | – | – | – | – |
| `suggest_chips` | ✓ | – | – | – | – |

Rules:

- Anonymous sessions may use only the Orchestrator and FAQ columns.
- Host-only actions (`confirm_booking`, `confirm_cancel`, `confirm_reschedule`, discard) are in no
  agent's list. They are buttons the patient presses.
- No agent has database access, raw queries or credentials.
- Adding a tool to an agent means changing this table, a review, and a permission test.
