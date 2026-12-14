"""RTE-18: routing accuracy on the labelled set (issue #44).

The real number comes from ``python -m assistant.spike`` against a live model, which needs a key
and is run outside CI. It is recorded in docs/agents.md and is PROVISIONAL: it was measured on a
stand-in model (Groq free tier, openai/gpt-oss-120b), not the production model. These tests
check what CI can: the set, the harness, and that the orchestrator prompt the number was
measured on is the one the live turn path uses.
"""

from pathlib import Path

from assistant.prompts import ORCHESTRATOR_PROMPT
from assistant.rollout import Rollout
from assistant.runtime import Session, TaskState, orchestrator_context
from assistant.spike import load_routing_set, routing_accuracy, run_routing_eval

from .test_spike import oracle_model

AGENTS_DOC = Path(__file__).resolve().parents[2] / "docs" / "agents.md"
THRESHOLD = 0.95


def test_rte_18_the_labelled_set_covers_every_route_with_100_messages():
    cases = load_routing_set()

    assert len(cases) == 100
    assert {c.expected for c in cases} == {
        "booking",
        "reschedule",
        "cancellation",
        "faq",
        "handoff",
        "reply",
    }


def test_rte_18_a_router_that_matches_the_labels_clears_the_95_percent_bar():
    cases = load_routing_set()

    assert routing_accuracy(run_routing_eval(oracle_model(cases), cases)) >= THRESHOLD


def test_rte_18_the_measured_prompt_is_the_prompt_the_live_turn_uses():
    live = Rollout().resolve("orchestrator", "any-session").prompt

    assert live == ORCHESTRATOR_PROMPT


def test_rte_18_a_fresh_session_sees_no_clarification_text_in_its_context():
    fresh = orchestrator_context(
        Session(session_id="s", authenticated=True), "hello", "Tuesday 1 December 2026, 09:30 IST"
    )
    asked = Session(session_id="s", authenticated=True, task_state=TaskState(clarifications=1))

    assert "clarifications" not in fresh
    assert "clarifications_asked=1" in orchestrator_context(asked, "hello", "x")


def test_rte_18_the_recorded_result_says_which_model_and_that_it_is_provisional():
    text = AGENTS_DOC.read_text()

    assert "95.0% (95 of 100)" in text
    assert "openai/gpt-oss-120b" in text
    assert "PROVISIONAL" in text
