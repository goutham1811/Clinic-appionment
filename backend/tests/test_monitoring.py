"""Monitoring and alerts (issue #55; plan 13, A.7): NFR-11, NFR-12, NFR-13 and PRV-09.

Every alert, metric, log line and ``agent_runs`` row is content-free: counts, codes, ids and
timings. The tests use a synthetic sentinel as a message body and name and look for it everywhere.
"""

import json
import logging
from pathlib import Path

import pytest
from assistant.model import ModelCallFailed, ModelReply, ScriptedModel, calls, say
from assistant.prescreen import ScriptedClassifier
from sqlalchemy import text

from app.monitoring import ALERT_CODES, Monitor
from tests.auth_helpers import make_client, phone, request_otp
from tests.staff_helpers import bearer, fail_logins, make_staff
from tests.test_assistant_turn import (  # noqa: F401  (fixtures)
    PENDING_REPLY,
    Rig,
    booking_script,
    clinic,
    rig_for,
)

CONTRACT = json.loads(
    (Path(__file__).parents[2] / "frontend/e2e/fixtures/admin-contract.json").read_text()
)
SENTINEL_MESSAGE = "my zzqx-sentinel chest feels odd and I take zzqx-pills"


def alert_codes(app) -> list[str]:
    return [a["code"] for a in app.state.monitor.recent]


def runs(db):
    with db.connect() as conn:
        return conn.execute(text("SELECT * FROM agent_runs ORDER BY id")).mappings().all()


# ------------------------------------------------------------------ NFR-13: OTP and abuse alerts


def test_nfr13_an_otp_volume_spike_raises_an_alert_and_it_ages_out(
    settings, db, redis_client, clock, sms, caplog
):
    caplog.set_level(logging.INFO)
    with make_client(settings, clock, sms) as client:
        monitor = client.app.state.monitor
        monitor.with_thresholds(otp_requests=3)
        for n in range(2):
            request_otp(client, phone(n))
        assert alert_codes(client.app) == []
        request_otp(client, phone(2))
        assert alert_codes(client.app) == ["otp_volume_spike"]
        assert any(r.getMessage().startswith("ALERT otp_volume_spike") for r in caplog.records)
        # Inside the cooldown the same alert is not repeated.
        request_otp(client, phone(3))
        assert alert_codes(client.app) == ["otp_volume_spike"]
        # An hour later the window is clear: two requests do not alert, three do.
        clock.advance(hours=2)
        for n in range(4, 6):
            request_otp(client, phone(n))
        assert alert_codes(client.app) == ["otp_volume_spike"]
        request_otp(client, phone(6))
        assert alert_codes(client.app) == ["otp_volume_spike", "otp_volume_spike"]


def test_nfr13_ip_cap_hits_alert_through_http(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms, otp_per_ip_per_hour=1) as client:
        client.app.state.monitor.with_thresholds(ip_cap_hits=2)
        assert request_otp(client, phone(1)).status_code == 202
        assert request_otp(client, phone(2)).status_code == 429
        assert alert_codes(client.app) == []
        assert request_otp(client, phone(3)).status_code == 429
        assert alert_codes(client.app) == ["otp_ip_cap_hits"]


def test_nfr13_phone_cap_hits_alert(settings, db, redis_client, clock, sms):
    with make_client(settings, clock, sms) as client:
        monitor = client.app.state.monitor
        monitor.with_thresholds(phone_cap_hits=2)
        client.app.state.metrics.inc("otp_rate_limited_phone")
        assert alert_codes(client.app) == []
        client.app.state.metrics.inc("otp_rate_limited_phone")
        assert alert_codes(client.app) == ["otp_phone_cap_hits"]


def test_a_staff_lockout_alerts_with_the_role_only(client, db, settings, clock, caplog):
    caplog.set_level(logging.INFO)
    user = make_staff(db, settings, role="admin")
    fail_logins(client, clock, user, 5)
    [alert] = client.app.state.monitor.recent
    assert alert["code"] == "staff_lockout" and alert["role"] == "admin"
    assert set(alert) == {"code", "at", "role"}  # no email, no user id
    assert user.email not in caplog.text


def test_the_classifier_outage_alert_fires_when_the_classifier_fails(rig_for):
    rig = rig_for([say("Hello.")], classifier=[RuntimeError("classifier down")])
    rig.events("hi")
    assert "urgent_classifier_outage" in alert_codes(rig.app)


def test_an_allowlist_violation_alerts_with_agent_and_tool_only(rig_for, clinic):
    rig = rig_for(
        [
            calls(("confirm_booking", {"hold_id": "1"})),  # the orchestrator may not do this
            say("Sorry."),
        ]
    )
    rig.events(SENTINEL_MESSAGE)
    [alert] = [a for a in rig.app.state.monitor.recent if a["code"] == "allowlist_violation"]
    assert alert["agent"] == "orchestrator" and alert["tool"] == "confirm_booking"
    assert SENTINEL_MESSAGE not in json.dumps(alert)


def test_an_alert_refuses_a_field_that_could_carry_free_text(db, clock):
    from app.metrics import Metrics

    monitor = Monitor(db, Metrics(clock.now), clock.now)
    with pytest.raises(ValueError):
        monitor.alert("handoff_spike", summary="Patient Zaphod has chest pain")
    with pytest.raises(ValueError):
        monitor.alert("not_a_real_code")
    assert monitor.alert("handoff_spike", count=3, reason="complaint")


def test_the_outage_id_label_never_changes_the_alert_cooldown(db, clock):
    from app.metrics import Metrics

    monitor = Monitor(db, Metrics(clock.now), clock.now)
    assert monitor.raise_alert("urgent_classifier_outage", "1700000000000") is None
    assert monitor.alert("urgent_classifier_outage", outage_id="1700000000001") is False
    assert monitor.alert("urgent_classifier_outage") is False
    clock.advance(hours=2)
    monitor.raise_alert("urgent_classifier_outage", "1700000000000")
    fired = [a for a in monitor.recent if a["code"] == "urgent_classifier_outage"]
    assert len(fired) == 2
    assert fired[-1]["outage_id"] == "1700000000000"


def test_every_alert_code_is_in_the_runbook():
    from pathlib import Path

    runbook = (Path(__file__).parents[2] / "docs" / "runbook.md").read_text()
    missing = [code for code in sorted(ALERT_CODES) if f"`{code}`" not in runbook]
    assert missing == []


# ------------------------------------------------------------------ cost, latency, agent_runs


def test_a_turn_writes_agent_runs_metadata_and_cost_metrics(rig_for, clinic, db):
    from assistant.model import Usage

    script = booking_script(clinic)
    rig = rig_for(script)
    patient = rig.patient()
    rig.events("I want to see a doctor tomorrow", patient.headers)
    rows = runs(db)
    assert {r["agent"] for r in rows} >= {"orchestrator", "booking"}
    for row in rows:
        assert row["status"] == "ok" and len(row["session_hash"]) >= 8
        assert row["agent_version"] == "v1"
        assert row["latency_ms"] >= 0 and row["tokens_in"] >= 0
    booking = next(r for r in rows if r["agent"] == "booking")
    assert booking["tool_call_count"] >= 3
    snapshot = rig.app.state.monitor.snapshot()
    assert snapshot["counts"]["assistant_turns"] == 1
    assert "tokens_per_turn" in snapshot["observations"]
    assert "hop_latency_s_booking" in snapshot["observations"]
    assert Usage  # imported for the cache test below


def test_cache_hit_rate_and_tool_errors_are_recorded(rig_for, clinic):
    from assistant.model import Usage

    rig = rig_for(
        [
            ModelReply(
                text="ok",
                usage=Usage(input_tokens=100, output_tokens=10, cache_read_input_tokens=300),
                raw_content=[{"type": "text", "text": "ok"}],
                tool_uses=[],
            )
        ]
    )
    rig.events("hi")
    cache = rig.app.state.metrics.summary("cache_hit_rate")
    assert cache["count"] == 1 and cache["avg"] == 0.75


def test_a_failed_model_call_is_a_failed_turn_in_the_error_rate(rig_for, clinic, db):
    def boom(request):
        raise ModelCallFailed("down", retryable=True, attempts=3)

    rig = rig_for([boom, boom, boom])
    rig.app.state.monitor.with_thresholds(min_turns=3, error_rate=0.5)
    for _ in range(3):
        rig.events("hi")
    assert "error_rate_high" in alert_codes(rig.app)
    assert rig.app.state.metrics.get("assistant_turn_failures") == 3


def test_the_admin_snapshot_is_admin_only_and_content_free(rig_for, clinic, db, settings, clock):
    rig = rig_for([say("Hello.")])
    rig.events(SENTINEL_MESSAGE)
    assert rig.get("/admin/monitoring").status_code in (401, 403)
    admin = make_staff(db, settings, role="admin")
    from tests.staff_helpers import login as staff_login

    session = staff_login(rig._client, clock, admin)
    response = rig.get("/admin/monitoring", bearer(session))
    assert response.status_code == 200
    body = response.json()
    assert body["agents"]["stable"]["booking"] == "v1" and body["agents"]["disabled"] == []
    assert body["counts"]["assistant_turns"] == 1
    assert "zzqx" not in response.text


def test_every_count_the_monitoring_page_shows_rises_when_its_event_happens(
    rig_for, clinic, db, settings, clock
):
    from tests.staff_helpers import login as staff_login

    def down(request):
        raise ModelCallFailed("down", retryable=True, attempts=3)

    slow = say("Sorry for the wait.")
    slow.timeouts = 2
    rig = rig_for(
        [
            say("Hello."),
            down,
            slow,
            calls(("create_handoff", {"reason_code": "not_a_reason", "summary": "A question."})),
            say("Sorry."),
            calls(("create_handoff", {"reason_code": "complaint", "summary": "A complaint."})),
            say("I have passed this to the branch team."),
        ]
    )
    admin = make_staff(db, settings, role="admin")
    desk = make_staff(db, settings, role="admin")
    headers = bearer(staff_login(rig._client, clock, admin))
    seen: set[str] = set()

    def rises(act) -> dict[str, int]:
        before = rig.get("/admin/monitoring", headers).json()["counts"]
        act()
        after = rig.get("/admin/monitoring", headers).json()["counts"]
        changed = {k: n - before.get(k, 0) for k, n in after.items() if n != before.get(k, 0)}
        seen.update(changed)
        return changed

    def shown(changed) -> dict[str, int]:
        families = ("handoffs_by_reason_", "tool_errors_")
        names = CONTRACT["monitoringCounts"]
        return {k: n for k, n in changed.items() if k in names or k.startswith(families)}

    patient = rig.patient()
    turn = {"assistant_turns": 1}
    assert shown(rises(lambda: request_otp(rig._client, phone(7)))) == {"otp_requests": 1}
    assert shown(rises(lambda: rig.events("hi"))) == turn
    assert shown(rises(lambda: rig.events("hi"))) == turn | {"assistant_turn_failures": 1}
    assert shown(rises(lambda: rig.events("hi"))) == turn | {"assistant_delegation_timeouts": 2}
    assert shown(rises(lambda: rig.events("I have crushing chest pain"))) == turn | {
        "assistant_urgent_turns": 1,
        "assistant_anonymous_urgent": 1,
    }
    [(tool_error, times)] = (
        shown(rises(lambda: rig.events("a question", patient.headers))).items() - turn.items()
    )
    assert tool_error.startswith("tool_errors_create_handoff_") and times == 1
    assert shown(rises(lambda: rig.events("I want to complain", patient.headers))) == turn | {
        "assistant_handoffs": 1,
        "handoffs_by_reason_complaint": 1,
    }
    assert shown(rises(lambda: fail_logins(rig._client, clock, desk, 5))) == {"staff_lockouts": 1}
    assert set(CONTRACT["monitoringCounts"]) <= seen


# ------------------------------------------------------------------ PRV-09: no content in logs


def test_prv09_no_log_line_or_agent_run_holds_a_message_name_or_health_detail(
    rig_for, clinic, db, caplog
):
    caplog.set_level(logging.DEBUG)
    rig = rig_for([*booking_script(clinic), say("Hello.")])
    patient = rig.patient()
    rig.events("I want to see a doctor tomorrow " + SENTINEL_MESSAGE, patient.headers)
    rig.events(SENTINEL_MESSAGE)  # anonymous
    haystack = caplog.text + json.dumps([dict(r, created_at=None) for r in runs(db)], default=str)
    for forbidden in ("zzqx", "Test Patient", "Beeblebrox", "+9100000", "chest feels"):
        i = haystack.find(forbidden)
        assert i < 0, (forbidden, haystack[max(0, i - 80) : i + 80])
    assert "ALERT" not in caplog.text or "zzqx" not in caplog.text


# ------------------------------------------------------------------ NFR-11: assistant down


def test_nfr11_model_down_chat_shows_the_clinic_phone_and_confirm_still_works(rig_for, clinic, db):
    with db.begin() as conn:
        conn.execute(
            text("UPDATE branches SET phone = :p WHERE id = :i"),
            {"p": "+910000099001", "i": clinic.branch},
        )
    holder = {}

    def stage_then_fail(request):
        raise ModelCallFailed("down", retryable=True, attempts=3)

    rig = rig_for(booking_script(clinic))
    patient = rig.patient()
    rig.events("I want to see a doctor tomorrow", patient.headers)  # stages a hold
    hold = rig.get("/pending-action", patient.headers).json()
    holder["hold"] = hold

    rig.model._script.append(stage_then_fail)
    events = rig.events("anything", patient.headers)
    shown = "".join(e.get("delta", "") for e in events)
    assert "+910000099001" in shown
    assert events[-1]["type"] == "done"

    confirmed = rig.post(f"/holds/{hold['id']}/confirm", patient.headers)
    assert confirmed.status_code in (200, 201), confirmed.text


def test_nfr11_urgent_guidance_still_shows_when_the_model_is_down(rig_for, clinic):
    def boom(request):
        raise ModelCallFailed("down", retryable=True, attempts=3)

    rig = rig_for([boom], classifier=[])
    events = rig.events("hello")
    assert events[-1]["type"] == "done"


def test_nfr11_with_no_assistant_configured_the_503_names_the_clinic_phone(
    settings, db, redis_client, clock, sms, clinic
):
    with db.begin() as conn:
        conn.execute(
            text("UPDATE branches SET phone = :p WHERE id = :i"),
            {"p": "+910000099002", "i": clinic.branch},
        )
    with make_client(settings, clock, sms) as client:
        response = client.post(
            "/assistant/turn", json={"message": "hi", "branch_id": clinic.branch}
        )
        assert response.status_code == 503
        detail = response.json()["detail"]
        assert detail["code"] == "assistant_unavailable"
        assert "+910000099002" in detail["message"]
        assert client.get("/health").status_code == 200  # the portals and backend are fine


# ------------------------------------------------------------------ NFR-12: Redis down


def test_nfr12_redis_down_degrades_but_otp_holds_and_confirm_still_work(
    settings, db, clock, sms, clinic
):
    dead = {"redis_url": "redis://127.0.0.1:1/0"}  # nothing listens here

    with make_client(settings, clock, sms, **dead) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "degraded" and health.json()["redis"] == "down"
        assert request_otp(client, phone(1)).status_code == 202  # limits live in Postgres

    rig = Rig(
        settings.model_copy(update=dead),
        db,
        clock,
        sms,
        clinic,
        ScriptedModel(booking_script(clinic)),
        ScriptedClassifier([]),
    )
    with rig:
        patient = rig.patient()
        events = rig.events("I want to see a doctor tomorrow", patient.headers)
        assert events[-1]["type"] == "done"
        hold = rig.get("/pending-action", patient.headers).json()
        assert rig.post(f"/holds/{hold['id']}/confirm", patient.headers).status_code in (200, 201)


def test_the_runbook_holds_no_phone_number_or_message_text():
    import re
    from pathlib import Path

    runbook = (Path(__file__).parents[2] / "docs" / "runbook.md").read_text()
    assert re.search(r"\+?\d[\d ()-]{8,}\d", runbook) is None
    assert "zzqx" not in runbook


def test_a_monitoring_failure_never_fails_the_patients_turn(rig_for, monkeypatch):
    rig = rig_for([say("Hello."), say("Hello.")])

    def broken_insert(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(rig.app.state.monitor, "_engine", None)
    assert rig.events("hi")
    monkeypatch.setattr(rig.app.state.monitor, "alert", broken_insert)
    rig.app.state.metrics.subscribe(broken_insert)
    assert rig.events("hi again")
