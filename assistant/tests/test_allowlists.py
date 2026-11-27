"""``allowlists.py`` must match the permission table in plan section 7.1, row for row."""

import re
from pathlib import Path

from assistant.allowlists import ALLOWLISTS

PLAN = Path(__file__).resolve().parents[2] / "docs" / "plan.md"
COLUMNS = ["orchestrator", "booking", "reschedule", "cancellation", "faq"]


def plan_table() -> dict[str, set[str]]:
    lines = PLAN.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| Method or tool |"))
    allowed: dict[str, set[str]] = {column: set() for column in COLUMNS}
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        first, *marks = [cell.strip() for cell in line.strip("|").split("|")]
        tools = re.findall(r"`([a-z_]+)`", first)
        for column, mark in zip(COLUMNS, marks, strict=True):
            if mark == "✓":
                allowed[column].update(tools)
    return allowed


def test_allowlists_match_the_plan_table():
    assert {agent: set(tools) for agent, tools in ALLOWLISTS.items()} == plan_table()
