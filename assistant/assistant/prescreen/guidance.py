"""Server-authored emergency text (plan 8.6, D50, D53). No model writes any of it.

The card is 112/108 first, then the branch's emergency contact (every branch's when none is
selected). It never offers OTP login and gives no medical advice. The reminder is the one-line
form shown on later unscreened messages in the same session.
"""

from __future__ import annotations

from dataclasses import dataclass

EMERGENCY_NUMBERS = "112 or 108"


@dataclass(frozen=True)
class BranchContact:
    branch_id: str
    name: str
    emergency_contact: str


def _contacts(branches: list[BranchContact], branch_id: str | None) -> list[BranchContact]:
    selected = [branch for branch in branches if branch.branch_id == branch_id]
    return selected or branches


def emergency_card(branches: list[BranchContact], branch_id: str | None) -> str:
    lines = [
        f"If this is a medical emergency, call {EMERGENCY_NUMBERS} now.",
        *(
            f"{b.name} emergency contact: {b.emergency_contact}"
            for b in _contacts(branches, branch_id)
        ),
    ]
    return "\n".join(lines)


def unscreened_reminder(branches: list[BranchContact], branch_id: str | None) -> str:
    contacts = " or ".join(
        f"{b.name} on {b.emergency_contact}" for b in _contacts(branches, branch_id)
    )
    if not contacts:  # no branch is configured: the emergency numbers alone
        return f"If anyone needs urgent help, call {EMERGENCY_NUMBERS}."
    return f"If anyone needs urgent help, call {EMERGENCY_NUMBERS}, or call {contacts}."
