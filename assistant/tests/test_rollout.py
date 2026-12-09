"""Per-agent canary, rollback and kill switch (plan 13; NFR-14) and the prompt-cache layout
check (plan 8.8; NFR-15)."""

from assistant.allowlists import ALLOWLISTS, BOOKING, FAQ, ORCHESTRATOR
from assistant.model import ScriptedModel, calls, say
from assistant.prompts import SHARED_RULES
from assistant.rollout import AgentVersion, Rollout
from assistant.runtime import (
    Config,
    Session,
    orchestrator_context,
    orchestrator_request,
    run_turn,
    specialist_context,
)
from assistant.tools import tools_for

from .helpers import make_world
from .test_turn_booking import BOOK_SATURDAY_MORNING

MARK = "CANARY-PROMPT-MARKER"


def canary_booking(rollout: Rollout, percent: int = 100) -> None:
    stable = rollout.stable(BOOKING)
    rollout.start_canary(
        BOOKING, AgentVersion("v2", stable.prompt + f"\n{MARK}\n", stable.allowlist), percent
    )


def systems_by_role(model: ScriptedModel) -> dict[str, str]:
    return {request.role: request.system for request in model.requests}


def run_booking_turn(rollout: Rollout, session: Session | None = None):
    _, backend, default = make_world()
    model = ScriptedModel(
        [calls(("delegate", BOOK_SATURDAY_MORNING)), calls(("list_my_profiles", {}))]
    )
    try:
        result = run_turn(
            model=model,
            backend=backend,
            session=session or default,
            message="book cardiology",
            config=Config(rollout=rollout),
        )
    except AssertionError:  # the script ends after the Booking Agent's first call: enough
        result = None
    return model, result


# --------------------------------------------------------------------------- NFR-14


def test_nfr14_every_agent_starts_on_v1_with_its_allowlist():
    rollout = Rollout()
    for agent in (ORCHESTRATOR, BOOKING, FAQ):
        assert rollout.resolve(agent, "any-session").version == "v1"
        assert rollout.resolve(agent, "any-session").allowlist == ALLOWLISTS[agent]


def test_nfr14_canary_moves_only_the_chosen_agents_sessions():
    rollout = Rollout()
    canary_booking(rollout, percent=50)
    versions = {rollout.resolve(BOOKING, f"s{i}").version for i in range(200)}
    assert versions == {"v1", "v2"}
    share = sum(rollout.resolve(BOOKING, f"s{i}").version == "v2" for i in range(1000)) / 1000
    assert 0.35 < share < 0.65
    # The same session always gets the same version, and no other agent moved.
    assert rollout.resolve(BOOKING, "s7") == rollout.resolve(BOOKING, "s7")
    assert {rollout.resolve(FAQ, f"s{i}").version for i in range(50)} == {"v1"}


def test_nfr14_rolling_back_one_agent_leaves_the_others_alone():
    rollout = Rollout()
    canary_booking(rollout)
    rollout.start_canary(
        FAQ, AgentVersion("v2", rollout.stable(FAQ).prompt + "\nx", ALLOWLISTS[FAQ]), 100
    )
    rollout.rollback(BOOKING)
    assert rollout.resolve(BOOKING, "s1").version == "v1"
    assert MARK not in rollout.resolve(BOOKING, "s1").prompt
    assert rollout.resolve(FAQ, "s1").version == "v2"  # FAQ keeps its own canary
    assert rollout.resolve(ORCHESTRATOR, "s1").version == "v1"


def test_nfr14_promote_makes_the_canary_the_stable_version():
    rollout = Rollout()
    canary_booking(rollout, percent=10)
    rollout.promote(BOOKING)
    assert rollout.resolve(BOOKING, "any").version == "v2"
    rollout.rollback(BOOKING)  # nothing to roll back to once promoted: back to the prior stable
    assert rollout.resolve(BOOKING, "any").version == "v1"


def test_nfr14_the_turn_uses_the_resolved_prompt_for_that_agent_only():
    rollout = Rollout()
    canary_booking(rollout)
    model, _ = run_booking_turn(rollout)
    systems = systems_by_role(model)
    assert MARK in systems[BOOKING]
    assert MARK not in systems[ORCHESTRATOR]

    rollout.rollback(BOOKING)
    model, _ = run_booking_turn(rollout)
    assert MARK not in systems_by_role(model)[BOOKING]


def test_nfr14_a_canary_allowlist_is_what_the_executor_enforces():
    rollout = Rollout()
    stable = rollout.stable(BOOKING)
    narrowed = AgentVersion("v2", stable.prompt, stable.allowlist - {"list_my_profiles"})
    rollout.start_canary(BOOKING, narrowed, 100)
    model, result = run_booking_turn(rollout)
    booking_request = next(r for r in model.requests if r.role == BOOKING)
    assert "list_my_profiles" not in {t["name"] for t in booking_request.tools}


def test_nfr14_the_turn_reports_the_version_each_agent_ran():
    rollout = Rollout()
    canary_booking(rollout)
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            calls(
                (
                    "submit_result",
                    {"status": "needs_input", "facts": [], "question": "Which day?"},
                )
            ),
            say("Which day?"),
        ]
    )
    result = run_turn(
        model=model,
        backend=backend,
        session=session,
        message="book",
        config=Config(rollout=rollout),
    )
    assert result.versions[BOOKING] == "v2"
    assert result.versions[ORCHESTRATOR] == "v1"


def test_nfr14_the_kill_switch_disables_one_agent_without_a_deploy():
    rollout = Rollout()
    rollout.disable(BOOKING)
    _, backend, session = make_world()
    model = ScriptedModel(
        [
            calls(("delegate", BOOK_SATURDAY_MORNING)),
            say("That flow is unavailable."),
        ]
    )
    run_turn(
        model=model,
        backend=backend,
        session=session,
        message="book",
        config=Config(rollout=rollout),
    )
    assert not any(r.role == BOOKING for r in model.requests)
    rollout.enable(BOOKING)
    assert not rollout.is_disabled(BOOKING)


# --------------------------------------------------------------------------- NFR-15


def test_nfr15_every_agent_system_prompt_opens_with_the_same_stable_prefix():
    rollout = Rollout()
    for agent in (ORCHESTRATOR, BOOKING, FAQ):
        assert rollout.stable(agent).prompt.startswith(SHARED_RULES)


def test_nfr15_the_date_is_last_and_never_in_the_stable_prefix():
    _, backend, session = make_world()
    now_label = "Tuesday 01 December 2026, 09:30 IST"
    request = orchestrator_request([{"role": "user", "content": "x"}], Config())
    assert now_label not in request.system
    assert now_label not in str(request.tools)

    from assistant.delegation import Brief

    brief = Brief.model_validate(BOOK_SATURDAY_MORNING)
    contexts = {
        "orchestrator": orchestrator_context(session, "hello", now_label),
        "specialist": specialist_context(brief, session.task_state, "hello", now_label, {}),
    }
    for name, text in contexts.items():
        assert text.count(now_label) == 1, name
        stable_parts = [text.index(tag) for tag in ("<task_state>",) if tag in text]
        today_at = text.index("<today>")
        assert all(at < today_at for at in stable_parts), name
        # Only the patient's own (fenced) message may follow the date.
        after = text[today_at:].split("</today>", 1)[1].strip()
        assert after.startswith("<patient_message>"), name


def test_nfr15_tool_definitions_keep_one_stable_order():
    for agent in ALLOWLISTS:
        listed = [t["name"] for t in tools_for(agent)]
        assert listed == sorted(listed), agent
