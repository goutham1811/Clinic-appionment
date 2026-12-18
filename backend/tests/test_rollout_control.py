"""Admin control surface for per-agent canary, rollback, disable and enable (issue #113;
plan A.7 NFR-18 to NFR-25).

The model and classifier are scripted. The control routes, the shared state and the audit are
the production code on real PostgreSQL. A synthetic sentinel stands in for message text, a name
and a phone, and the tests look for it everywhere.
"""

import json
import logging
import subprocess
import sys
import time
from pathlib import Path

import pytest
from assistant.model import say
from assistant.rollout import CANDIDATES, AgentVersion
from sqlalchemy import text

from app.auth.staff import STAFF_ROLES
from tests.staff_helpers import audit_rows, bearer, login, make_staff
from tests.test_assistant_turn import (  # noqa: F401  (fixtures)
    PENDING_REPLY,
    Rig,
    booking_script,
    clinic,
    rig_for,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent  # the workers import ``tests.*``
AGENTS = ("orchestrator", "booking", "reschedule", "cancellation", "faq")
SENTINEL = "zzqx-sentinel"
SENTINEL_MESSAGE = f"my {SENTINEL} head hurts, call {SENTINEL}-name on +910000099999"
BASE = "/admin/agent-rollout"


@pytest.fixture(autouse=True)
def v2_candidate(monkeypatch):
    """A second version of the Booking Agent that an operator can try as a canary."""
    base = CANDIDATES["booking"]["v1"]
    versions = {
        **CANDIDATES["booking"],
        "v2": AgentVersion("v2", base.prompt + " v2", base.allowlist),
    }
    monkeypatch.setitem(CANDIDATES, "booking", versions)


@pytest.fixture
def rig(rig_for):
    return rig_for([])


def signed_in(rig, settings, role):
    user = make_staff(rig.db, settings, role=role)
    return user, bearer(login(rig._client, rig.clock, user))


def post(rig, headers, path, body=None):
    return rig._client.post(f"{BASE}{path}", json=body, headers=headers)


def operator(rig, settings):
    return signed_in(rig, settings, "agent_operator")


# ------------------------------------------------------------------ NFR-18: refused without it


@pytest.mark.parametrize("role", ["staff", "admin", "privacy_officer", None])
def test_nfr18_a_role_without_the_permission_is_refused_on_every_control_route(rig, settings, role):
    headers = {} if role is None else signed_in(rig, settings, role)[1]
    if role is None:  # a patient session is not a staff session at all
        headers = rig.patient().headers
    requests = [
        ("get", "", None),
        ("post", "/booking/canary", {"version": "v2", "percent": 10}),
        ("post", "/booking/promote", None),
        ("post", "/booking/rollback", None),
        ("post", "/booking/disable", None),
        ("post", "/booking/enable", None),
    ]
    for method, path, body in requests:
        if method == "get":
            response = rig._client.get(f"{BASE}{path}", headers=headers)
        else:
            response = post(rig, headers, path, body)
        assert response.status_code in (401, 403), (role, path, response.text)
    assert audit_rows(rig.db, "rollout.disable") == []


def test_nfr18_no_session_is_refused(rig):
    assert rig._client.get(BASE).status_code == 401
    assert post(rig, {}, "/booking/disable").status_code == 401


# ------------------------------------------------------------------ NFR-19: the narrow role


def test_nfr19_the_operator_can_start_promote_roll_back_disable_and_enable(rig, settings):
    _, h = operator(rig, settings)
    assert post(rig, h, "/booking/canary", {"version": "v2", "percent": 25}).status_code == 200
    state = rig._client.get(BASE, headers=h).json()["agents"]["booking"]
    assert state["canary"] == "v2" and state["percent"] == 25 and state["stable"] == "v1"
    assert post(rig, h, "/booking/promote").status_code == 200
    state = rig._client.get(BASE, headers=h).json()["agents"]["booking"]
    assert state["stable"] == "v2" and state["canary"] is None and state["previous"] == "v1"
    assert post(rig, h, "/booking/rollback").status_code == 200
    state = rig._client.get(BASE, headers=h).json()["agents"]["booking"]
    assert state["stable"] == "v1" and state["previous"] is None
    assert post(rig, h, "/faq/disable").status_code == 200
    assert rig._client.get(BASE, headers=h).json()["agents"]["faq"]["disabled"] is True
    assert post(rig, h, "/faq/enable").status_code == 200
    assert rig._client.get(BASE, headers=h).json()["agents"]["faq"]["disabled"] is False


def test_nfr19_bad_input_is_refused(rig, settings):
    _, h = operator(rig, settings)
    assert post(rig, h, "/nobody/disable").status_code == 404
    assert post(rig, h, "/booking/canary", {"version": "v9", "percent": 10}).status_code == 422
    assert post(rig, h, "/booking/canary", {"version": "v2", "percent": 101}).status_code == 422
    assert post(rig, h, "/booking/promote").status_code == 409  # no canary to promote
    assert post(rig, h, "/booking/rollback").status_code == 409  # nothing to roll back


def test_nfr19_the_operator_cannot_reach_configuration_patient_data_or_break_glass(rig, settings):
    _, h = operator(rig, settings)
    patient = rig.patient()
    refused = [
        rig._client.get("/admin/branches", headers=h),
        rig._client.post("/admin/branches", json={}, headers=h),
        rig._client.put("/admin/policies/cancel_window_hours", json={}, headers=h),
        rig._client.get("/admin/users", headers=h),
        rig._client.get("/admin/monitoring", headers=h),
        rig._client.get("/admin/policies", headers=h),
        rig._client.post(f"/privacy/break-glass/profiles/{patient.profile_id}", json={}, headers=h),
        rig._client.get("/staff/handoffs", headers=h),
        rig._client.post("/staff/walk-ins", json={}, headers=h),
    ]
    assert [r.status_code for r in refused] == [403] * len(refused), [
        (r.url.path, r.status_code) for r in refused
    ]


def test_nfr19_the_role_is_a_staff_role_and_a_narrow_one():
    assert "agent_operator" in STAFF_ROLES


# ------------------------------------------------------------------ NFR-20: it survives a restart


def test_nfr20_state_persists_across_a_restart(rig_for, settings, clinic):
    first = rig_for([])
    _, h = operator(first, settings)
    assert post(first, h, "/booking/canary", {"version": "v2", "percent": 40}).status_code == 200
    assert post(first, h, "/faq/disable").status_code == 200
    second = rig_for([])  # a new app: a restarted process with nothing in memory
    _, h2 = operator(second, settings)
    agents = second._client.get(BASE, headers=h2).json()["agents"]
    assert agents["booking"]["canary"] == "v2" and agents["booking"]["percent"] == 40
    assert agents["faq"]["disabled"] is True
    assert second.app.state.rollout.is_disabled("faq")


# ------------------------------------------------------------------ NFR-21: two processes


def spawn(settings, refresh, agent, what):
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "tests.rollout_worker",
            settings.database_url,
            str(refresh),
            agent,
            what,
        ],
        cwd=BACKEND_DIR,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert json.loads(proc.stdout.readline())["ready"] is True
    return proc


def seen_at(proc) -> float:
    line = json.loads(proc.stdout.readline())
    proc.wait(timeout=10)
    assert line["seen"] is True
    return line["at"]


def test_nfr21_a_disable_is_effective_on_two_separate_processes_within_n_seconds(rig, settings):
    refresh = 1.0
    _, h = operator(rig, settings)
    workers = [spawn(settings, refresh, "booking", "disabled") for _ in range(2)]
    changed = time.time()
    assert post(rig, h, "/booking/disable").status_code == 200
    for worker in workers:
        assert seen_at(worker) - changed <= refresh + 1.0  # N plus the poll gap


def test_nfr21_a_rollback_is_effective_on_two_separate_processes_within_n_seconds(rig, settings):
    refresh = 1.0
    _, h = operator(rig, settings)
    assert post(rig, h, "/booking/canary", {"version": "v2", "percent": 100}).status_code == 200
    workers = [spawn(settings, refresh, "booking", "stable-v1") for _ in range(2)]
    changed = time.time()
    assert post(rig, h, "/booking/rollback").status_code == 200
    for worker in workers:
        assert seen_at(worker) - changed <= refresh + 1.0


def test_nfr21_the_refresh_interval_is_a_documented_setting_that_defaults_to_5(settings):
    assert settings.rollout_refresh_seconds == 5


# ------------------------------------------------------------------ NFR-22: unreadable state


class BrokenStore:
    def load(self):
        raise ConnectionError(f"{SENTINEL} detail that must not be logged")


def test_nfr22_unreadable_state_gives_unavailable_call_the_clinic_and_a_handoff_offer(
    rig_for, clinic
):
    rig = rig_for(booking_script(clinic))
    patient = rig.patient()
    rig.app.state.rollout._store = BrokenStore()
    events = rig.events("I want to book an appointment", patient.headers)
    reply = "".join(e["delta"] for e in events if e["type"] == "text")
    assert "not available" in reply and "+91 00000 00009" in reply  # the branch phone
    offers = [e["component"] for e in events if e["type"] == "ui"]
    assert [o["type"] for o in offers] == ["handoff_offer"]
    assert rig.model.requests == []  # no agent ran: nothing was guessed
    assert events[-1]["type"] == "done"


def test_nfr22_an_anonymous_patient_also_gets_the_phone_and_the_offer(rig_for, clinic):
    rig = rig_for([])
    rig.app.state.rollout._store = BrokenStore()
    events = rig.events("hello")
    assert any(e["type"] == "ui" and e["component"]["type"] == "handoff_offer" for e in events)
    assert rig.model.requests == []


def test_nfr22_a_disabled_agent_is_never_served_after_the_state_becomes_unreadable(
    rig_for, clinic, settings
):
    rig = rig_for([])
    _, h = operator(rig, settings)
    assert post(rig, h, "/booking/disable").status_code == 200
    rig.app.state.rollout._store = BrokenStore()
    rig.clock.advance(seconds=30)  # the cached copy is old: stale state is not used
    events = rig.events("hello")
    assert any(e["type"] == "ui" and e["component"]["type"] == "handoff_offer" for e in events)
    assert rig.model.requests == []


def test_nfr22_a_disabled_agent_gives_the_unavailable_offer_not_a_booking(
    rig_for, clinic, settings
):
    rig = rig_for(booking_script(clinic)[:1] + [say("Sure, one moment.")])
    patient = rig.patient()
    _, h = operator(rig, settings)
    assert post(rig, h, "/booking/disable").status_code == 200
    events = rig.events("I want to book an appointment", patient.headers)
    assert len(rig.model.requests) == 2  # orchestrator only: the Booking Agent never ran
    assert "agent_unavailable" in json.dumps(rig.model.requests[1].messages)
    reply = "".join(e["delta"] for e in events if e["type"] == "text")
    assert "+91 00000 00009" in reply  # the seeded branch phone, not model wording
    assert "Sure, one moment" not in reply
    offers = [e["component"] for e in events if e["type"] == "ui"]
    assert [o["type"] for o in offers] == ["handoff_offer"]
    assert events[-1]["type"] == "done"
    with rig.db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM pending_actions")).scalar_one() == 0


def test_nfr22_a_turn_on_a_disabled_specialist_keeps_the_orchestrators_telemetry(
    rig_for, clinic, settings
):
    rig = rig_for(booking_script(clinic)[:1] + [say("Sure, one moment.")])
    patient = rig.patient()
    _, h = operator(rig, settings)
    assert post(rig, h, "/booking/disable").status_code == 200
    rig.events("I want to book an appointment", patient.headers)
    with rig.db.connect() as conn:
        rows = conn.execute(text("SELECT agent, status FROM agent_runs")).mappings().all()
    assert [r["agent"] for r in rows] == ["orchestrator"]  # its model calls are not dropped
    assert rig.app.state.metrics.summary("tokens_per_turn")["count"] == 1


# ------------------------------------------------------------------ NFR-23: urgent path


def test_nfr23_the_pre_screen_still_handles_an_urgent_message_with_every_agent_disabled(
    rig, settings
):
    _, h = operator(rig, settings)
    for agent in AGENTS:
        assert post(rig, h, f"/{agent}/disable").status_code == 200
    events = rig.events("I have crushing chest pain")
    emergency = [e for e in events if e["type"] == "emergency"]
    assert emergency and "112" in emergency[0]["text"]
    assert rig.model.requests == []
    # and a normal message is unavailable, with the phone, not silent
    events = rig.events("hello")
    reply = "".join(e["delta"] for e in events if e["type"] == "text")
    assert "+91 00000 00009" in reply


def test_nfr23_the_pre_screen_runs_when_the_shared_state_is_unreadable(rig):
    rig.app.state.rollout._store = BrokenStore()
    events = rig.events("I have crushing chest pain")
    assert any(e["type"] == "emergency" for e in events)


# ------------------------------------------------------------------ NFR-24: audited, not fatal


def test_nfr24_every_change_is_audited_with_who_which_agent_which_action_and_versions(
    rig, settings
):
    user, h = operator(rig, settings)
    post(rig, h, "/booking/canary", {"version": "v2", "percent": 10})
    post(rig, h, "/booking/promote")
    post(rig, h, "/booking/rollback")
    post(rig, h, "/booking/disable")
    post(rig, h, "/booking/enable")
    rows = [r for r in audit_rows(rig.db) if r.entity == "agent_rollout"]
    assert [r.action for r in rows] == [
        "rollout.canary",
        "rollout.promote",
        "rollout.rollback",
        "rollout.disable",
        "rollout.enable",
    ]
    assert all(r.entity_id == "booking" and r.actor == f"user:{user.id}" for r in rows)
    canary, promote = rows[0], rows[1]
    assert canary.after["canary"] == "v2" and canary.after["percent"] == 10
    assert promote.before["stable"] == "v1" and promote.after["stable"] == "v2"
    assert rows[2].before["stable"] == "v2" and rows[2].after["stable"] == "v1"


def test_nfr24_a_refused_change_writes_no_audit_row(rig, settings):
    _, h = operator(rig, settings)
    post(rig, h, "/booking/promote")
    assert audit_rows(rig.db, "rollout.promote") == []


def test_nfr24_an_audit_and_metrics_failure_does_not_fail_the_patients_turn(
    rig, monkeypatch, caplog
):
    def boom(*args, **kwargs):
        raise RuntimeError(f"{SENTINEL} must not be logged")

    rig.app.state.rollout._store = BrokenStore()
    monkeypatch.setattr("app.api.assistant.write_audit", boom)
    monkeypatch.setattr(rig.app.state.metrics, "inc", boom)
    with caplog.at_level(logging.DEBUG):
        response = rig.turn("hello")
    assert response.status_code == 200
    assert "+91 00000 00009" in response.text
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert SENTINEL not in logged
    assert "RuntimeError" in logged  # the exception type is logged


def test_nfr24_an_unreadable_state_is_audited_and_alerts_once(rig):
    rig.app.state.rollout._store = BrokenStore()
    rig.turn("hello")
    rig.turn("hello again")  # inside the alert cooldown
    assert [a["code"] for a in rig.app.state.monitor.recent].count("rollout_state_unreadable") == 1
    assert len(audit_rows(rig.db, "rollout.state_unreadable")) == 1


# ------------------------------------------------------------------ NFR-25: content-free


def test_nfr25_audit_logs_and_metrics_hold_no_message_text_names_or_phones(
    rig_for, clinic, settings, caplog
):
    rig = rig_for([say("ok")])
    patient = rig.patient(child=True)
    _, h = operator(rig, settings)
    with caplog.at_level(logging.DEBUG):
        post(rig, h, "/booking/canary", {"version": "v2", "percent": 50})
        post(rig, h, "/booking/disable")
        rig.turn(SENTINEL_MESSAGE, patient.headers)
        rig.app.state.rollout._store = BrokenStore()
        rig.app.state.rollout.invalidate()
        rig.turn(SENTINEL_MESSAGE, patient.headers)
    with rig.db.connect() as conn:
        audit = json.dumps(
            [dict(r) for r in conn.execute(text("SELECT * FROM audit_log")).mappings()],
            default=str,
        )
        runs = json.dumps(
            [dict(r) for r in conn.execute(text("SELECT * FROM agent_runs")).mappings()],
            default=str,
        )
    logged = "\n".join(r.getMessage() for r in caplog.records)
    metrics = json.dumps(rig.app.state.monitor.snapshot(), default=str)
    state = rig._client.get(BASE, headers=h).text
    for private in (SENTINEL, "Zaphod", "+910000099999", "+910000007701"):
        for where in (audit, runs, logged, metrics, state):
            assert private not in where
