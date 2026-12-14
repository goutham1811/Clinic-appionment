"""PRM-09, PRM-10 and PRM-11: the permission table, its copy, and the executor against it."""

import re
import subprocess
import sys
from pathlib import Path

import pytest

from assistant.allowlists import ALLOWLISTS
from assistant.executor import BACKEND_TOOLS, RunSink, ToolExecutor

from .helpers import make_world
from .test_allowlists import COLUMNS, PLAN, plan_table

ROOT = PLAN.parent.parent
PERMISSIONS_DOC = ROOT / "docs" / "permissions.md"


def doc_table() -> dict[str, set[str]]:
    lines = PERMISSIONS_DOC.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| Method or tool |"))
    allowed: dict[str, set[str]] = {column: set() for column in COLUMNS}
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        first, *marks = [cell.strip() for cell in line.strip("|").split("|")]
        for column, mark in zip(COLUMNS, marks, strict=True):
            if mark == "✓":
                allowed[column].update(re.findall(r"`([a-z_]+)`", first))
    return allowed


def test_prm_10_allowlists_match_docs_permissions():
    assert {agent: set(tools) for agent, tools in ALLOWLISTS.items()} == doc_table()
    assert doc_table() == plan_table()


BLOCKED_DB_TURN = """
import sys
from importlib.abc import MetaPathFinder

BLOCKED = ("sqlalchemy", "psycopg", "psycopg2", "asyncpg", "sqlite3", "_sqlite3", "pymysql")


class BlockDatabaseDrivers(MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError("database access blocked: " + name)


sys.meta_path.insert(0, BlockDatabaseDrivers())

from assistant.model import ScriptedModel, calls, say
from assistant.runtime import run_turn
from tests.helpers import make_world
from tests.test_turn_booking import BOOK_SATURDAY_MORNING

_, backend, session = make_world()
model = ScriptedModel(
    [
        calls(("delegate", BOOK_SATURDAY_MORNING)),
        calls(("list_my_profiles", {})),
        calls(("submit_result", {"status": "done", "facts": ["ok"]})),
        say("Done."),
    ]
)
result = run_turn(model=model, backend=backend, session=session, message="book me in")
loaded = [m for m in sys.modules if m.split(".")[0] in BLOCKED]
assert not loaded, loaded
print("TURN_COMPLETED")
"""


def test_prm_09_a_turn_completes_with_database_drivers_blocked():
    package = Path(__file__).resolve().parents[1]
    run = subprocess.run(
        [sys.executable, "-c", BLOCKED_DB_TURN],
        cwd=package,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, run.stderr
    assert "TURN_COMPLETED" in run.stdout


ALL_TOOLS = sorted(set().union(*ALLOWLISTS.values()) | {"confirm_booking", "hold_slot"})


@pytest.mark.parametrize("agent", COLUMNS)
def test_prm_11_every_allowed_call_passes_and_every_other_call_is_rejected(agent):
    _, backend, session = make_world()
    executor = ToolExecutor(backend)
    for tool in ALL_TOOLS:
        outcome = executor.call(agent, session, tool, {}, RunSink())
        rejected = outcome == {"error": "tool_not_permitted"}
        assert rejected == (tool not in ALLOWLISTS[agent]), (agent, tool)


def test_prm_11_unimplemented_tools_are_not_available_not_rejected():
    _, backend, session = make_world()
    outcome = ToolExecutor(backend).call("orchestrator", session, "suggest_chips", {}, RunSink())
    assert outcome == {"error": "tool_not_available"}
    assert "suggest_chips" not in BACKEND_TOOLS
