"""What CI runs on a change (plan 11; NFR-09, NFR-10)."""

import json
from pathlib import Path

import pytest

from assistant import tools
from assistant.ci_scope import CORE_SUITES, fingerprints, scope_for
from assistant.rollout import AgentVersion, Rollout

MANIFEST = Path(__file__).resolve().parents[1] / "agent_fingerprints.json"


def test_nfr09_a_normal_change_runs_the_core_set_and_every_gate_suite():
    plan = scope_for(changed_agents=set())
    assert set(CORE_SUITES) <= set(plan)
    for gate in ("safety", "permissions", "routing", "injection"):
        assert gate in plan
    assert not any(suite.startswith("evals:") for suite in plan)


def test_nfr10_changing_one_agent_reruns_its_evals_plus_routing_and_end_to_end():
    plan = scope_for(changed_agents={"booking"})
    assert "evals:booking" in plan
    assert "routing" in plan and "e2e" in plan
    assert "evals:faq" not in plan and "evals:cancellation" not in plan


def test_nfr10_a_prompt_edit_changes_only_that_agents_fingerprint():
    rollout = Rollout()
    before = fingerprints(rollout)
    stable = rollout.stable("booking")
    rollout.start_canary(
        "booking", AgentVersion("v2", stable.prompt + " more", stable.allowlist), 100
    )
    rollout.promote("booking")
    after = fingerprints(rollout)
    assert {a for a in before if before[a] != after[a]} == {"booking"}


def test_nfr10_an_allowlist_edit_changes_only_that_agents_fingerprint():
    rollout = Rollout()
    before = fingerprints(rollout)
    stable = rollout.stable("faq")
    rollout.start_canary(
        "faq", AgentVersion("v2", stable.prompt, stable.allowlist | {"get_policy"}), 100
    )
    rollout.promote("faq")
    after = fingerprints(rollout)
    changed = {a for a in before if before[a] != after[a]}
    assert changed <= {"faq"}


@pytest.mark.parametrize(
    ("schema", "agents"),
    [
        (tools.TOOL_SCHEMAS["get_availability"], {"booking", "reschedule"}),
        # Specialists are also shown the result tool, which the orchestrator is not.
        (tools.SUBMIT_RESULT, {"booking", "cancellation", "faq", "reschedule"}),
    ],
    ids=["allowlisted tool", "result tool"],
)
def test_nfr10_a_tool_schema_edit_changes_the_fingerprint_of_every_agent_shown_it(
    monkeypatch, schema, agents
):
    """A model reads the schema as it reads the prompt, so editing it must rerun that agent."""
    before = fingerprints(Rollout())
    monkeypatch.setitem(schema, "description", schema["description"] + " Call it once.")
    after = fingerprints(Rollout())
    assert {a for a in before if before[a] != after[a]} == agents


def test_nfr10_the_committed_manifest_matches_the_code():
    """Change a prompt, allowlist or tool schema and this fails until the manifest is
    regenerated, so the change shows up in the diff that CI reads
    (``python -m assistant.ci_scope --write``)."""
    assert json.loads(MANIFEST.read_text()) == fingerprints(Rollout())
