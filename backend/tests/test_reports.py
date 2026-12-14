"""REP-01 to REP-05 and STF-09: admin aggregate reports (plan 9.8, D34, D37).

Conversations are rows in ``conversation_outcomes`` (one per patient session). Appointments and
handoffs are real rows. Every payload is checked for patient identity: counts and rates only.
"""

import json
from datetime import UTC, datetime, time
from types import SimpleNamespace

import pytest
from assistant.runtime import TurnResult
from sqlalchemy import text

from app.conversations import turn_outcome
from tests.factories import (
    make_account,
    make_appointment,
    make_branch,
    make_doctor,
    make_service,
    make_shift,
    make_specialty,
)
from tests.staff_helpers import bearer, login, make_staff

START, END = "2026-03-01", "2026-03-08"  # a week; branch-local dates, end exclusive
DAY = datetime(2026, 3, 3, 5, 0, tzinfo=UTC)  # 10:30 in India, inside the week
PRIVATE_NAME, PRIVATE_PHONE = "Zaphod Beeblebrox", "+910000009999"


@pytest.fixture
def world(db):
    with db.begin() as conn:
        spec = make_specialty(conn)
        service = make_service(conn, spec, duration_min=30)
        shift = make_shift(conn, "Day", time(9, 0), time(17, 0))  # 8 hours a day
        a = make_branch(conn, "Branch A")
        b = make_branch(conn, "Branch B")
        doc_a = make_doctor(
            conn,
            branch_id=a,
            specialty_id=spec,
            shift_id=shift,
            service_ids=[service],
            weekdays=[0, 1],
        )
        doc_b = make_doctor(
            conn,
            branch_id=b,
            specialty_id=spec,
            shift_id=shift,
            service_ids=[service],
            weekdays=[0],
            name="Dr. Other",
        )
        account, profile = make_account(conn, PRIVATE_PHONE)
        conn.execute(
            text("UPDATE patient_profiles SET name = :n WHERE id = :p"),
            {"n": PRIVATE_NAME, "p": profile},
        )
    return SimpleNamespace(
        a=a, b=b, doc_a=doc_a, doc_b=doc_b, service=service, account=account, profile=profile
    )


@pytest.fixture
def admin(client, db, settings, clock):
    return bearer(login(client, clock, make_staff(db, settings, role="admin")))


def convo(conn, n, branch, *, verified=True, goal=None, handoff=None, answers=None):
    if answers is None:
        answers = 1 if goal == "faq" else 0
    conn.execute(
        text(
            "INSERT INTO conversation_outcomes "
            "(session_hash, branch_id, started_at, verified, goal, handoff_kind, faq_answers) "
            "VALUES (:h, :b, :t, :v, :g, :k, :f)"
        ),
        {
            "h": f"s{n:011d}",
            "b": branch,
            "t": DAY,
            "v": verified,
            "g": goal,
            "k": handoff,
            "f": answers,
        },
    )


def report(client, admin, **params):
    response = client.get(
        "/admin/reports", params={"start": START, "end": END, **params}, headers=admin
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_rep01_containment_is_goal_without_handoff_over_verified_conversations(
    client, db, world, admin
):
    with db.begin() as conn:
        convo(conn, 1, world.a, goal="booking")
        convo(conn, 2, world.a, goal="cancellation")
        convo(conn, 3, world.a, goal="faq", handoff="other")  # reached a goal but opened a handoff
        convo(conn, 4, world.a)  # no goal, no handoff: not contained
    block = report(client, admin, branch_id=world.a)["overall"]["containment"]
    assert block["verified_conversations"] == 4
    assert block["contained"] == 2
    assert block["rate"] == 0.5


def test_rep02_urgent_and_patient_requested_handoffs_are_separate_and_not_counted_against(
    client, db, world, admin
):
    with db.begin() as conn:
        convo(conn, 1, world.a, goal="booking")
        convo(conn, 2, world.a, goal="reschedule")
        convo(conn, 3, world.a, handoff="urgent")
        convo(conn, 4, world.a, handoff="patient_requested")
        convo(conn, 5, world.a, handoff="patient_requested")
    block = report(client, admin)["overall"]["containment"]
    assert block["urgent_handoffs"] == 1
    assert block["patient_requested_handoffs"] == 2
    assert block["contained"] == 2
    assert block["rate"] == 1.0  # the three separate-line conversations are not in the rate


def test_rep03_anonymous_faq_answers_are_a_separate_line(client, db, world, admin):
    with db.begin() as conn:
        convo(conn, 1, world.a, goal="booking")
        convo(conn, 2, world.a, goal="faq", verified=False)
        convo(conn, 3, world.a, goal="faq", verified=False, answers=3)
    body = report(client, admin)["overall"]
    assert body["anonymous_faq"]["answers"] == 4  # one session with three answers, one with one
    assert body["containment"]["verified_conversations"] == 1
    assert body["containment"]["rate"] == 1.0


def test_rep04_per_branch_and_overall_figures(client, db, world, admin):
    with db.begin() as conn:
        common = {"account_id": world.account, "profile_id": world.profile, "start_at": DAY}
        # Branch A: 3 confirmed-or-done, 1 cancelled, 1 no-show (separate hours, no overlap).
        for i, status in enumerate(["confirmed", "completed", "cancelled", "no_show"]):
            make_appointment(
                conn,
                **{**common, "start_at": DAY.replace(hour=5 + i)},
                status=status,
                doctor_id=world.doc_a,
                service_id=world.service,
                branch_id=world.a,
            )
        make_appointment(
            conn,
            **{**common, "start_at": DAY.replace(hour=10)},
            status="completed",
            doctor_id=world.doc_a,
            service_id=world.service,
            branch_id=world.a,
        )
        make_appointment(
            conn,
            **common,
            status="confirmed",
            doctor_id=world.doc_b,
            service_id=world.service,
            branch_id=world.b,
        )
        for branch, reason, kind in [
            (world.a, "complaint", "normal"),
            (world.a, "complaint", "normal"),
            (world.a, "urgent", "urgent"),
            (world.b, "patient_request", "normal"),
        ]:
            conn.execute(
                text(
                    "INSERT INTO handoffs (account_id, branch_id, reason_code, priority, "
                    "source_agent, status, opened_at, closed_at) "
                    "VALUES (:a, :b, :r, :p, 'orchestrator', 'closed', :t, :t)"
                ),
                {"a": world.account, "b": branch, "r": reason, "p": kind, "t": DAY},
            )
    body = report(client, admin)
    by_branch = {b["branch_id"]: b for b in body["branches"]}
    a, b = by_branch[world.a], by_branch[world.b]
    assert a["bookings"] == {
        "total": 5,
        "confirmed": 1,
        "completed": 2,
        "cancelled": 1,
        "no_show": 1,
    }
    assert a["cancellation_rate"] == 0.2  # 1 of 5
    assert a["no_show_rate"] == pytest.approx(1 / 3)  # 1 of 3 that were completed or no-show
    assert a["handoffs"]["total"] == 3
    assert a["handoffs"]["by_reason"] == {"complaint": 2, "urgent": 1}
    # Week of 1-8 March 2026: Monday 2 and Tuesday 3 fall in it for A (2 days x 8 h).
    assert a["utilization"]["available_minutes"] == 2 * 8 * 60
    assert a["utilization"]["booked_minutes"] == 4 * 30  # cancelled time does not count
    assert a["utilization"]["rate"] == pytest.approx(120 / 960)
    assert b["bookings"]["total"] == 1
    assert b["utilization"]["available_minutes"] == 8 * 60  # one Monday
    assert b["handoffs"]["by_reason"] == {"patient_request": 1}

    overall = body["overall"]
    assert overall["bookings"]["total"] == 6
    assert overall["handoffs"]["total"] == 4
    assert overall["handoffs"]["by_reason"] == {"complaint": 2, "urgent": 1, "patient_request": 1}
    assert overall["utilization"]["available_minutes"] == 24 * 60
    assert overall["cancellation_rate"] == pytest.approx(1 / 6)

    only_b = report(client, admin, branch_id=world.b)
    assert [x["branch_id"] for x in only_b["branches"]] == [world.b]
    assert only_b["overall"]["bookings"]["total"] == 1


def test_a_report_with_no_data_has_null_rates_not_errors(client, world, admin):
    body = report(client, admin)["overall"]
    assert body["containment"]["rate"] is None
    assert body["cancellation_rate"] is None and body["no_show_rate"] is None


def test_rep05_stf09_payload_is_counts_and_rates_only(client, db, world, admin):
    with db.begin() as conn:
        make_appointment(
            conn,
            account_id=world.account,
            profile_id=world.profile,
            start_at=DAY,
            doctor_id=world.doc_a,
            service_id=world.service,
            branch_id=world.a,
        )
        convo(conn, 1, world.a, goal="booking")
        conn.execute(
            text(
                "INSERT INTO handoffs (account_id, branch_id, reason_code, source_agent, summary, "
                "opened_at) VALUES (:a, :b, 'complaint', 'orchestrator', :s, :t)"
            ),
            {"a": world.account, "b": world.a, "s": f"{PRIVATE_NAME} {PRIVATE_PHONE}", "t": DAY},
        )
    raw = client.get("/admin/reports", params={"start": START, "end": END}, headers=admin).text
    for private in (PRIVATE_NAME, PRIVATE_PHONE, "Test Patient", "@example"):
        assert private not in raw

    def leaves(node, path=""):
        if isinstance(node, dict):
            for key, value in node.items():
                yield from leaves(value, f"{path}/{key}")
        elif isinstance(node, list):
            for item in node:
                yield from leaves(item, path)
        else:
            yield path, node

    for path, value in leaves(json.loads(raw)):
        key = path.rsplit("/", 1)[-1]
        if isinstance(value, str):
            assert key in {"start", "end", "name"} or path.startswith("/overall/handoffs/by_reason")
        # "patient_requested_handoffs" is a count of a handoff kind, not a patient field.
        cleaned = path.replace("patient_requested", "")
        assert not any(w in cleaned for w in ("patient", "profile", "account", "phone", "message"))


def test_only_an_admin_can_open_reports(client, db, settings, clock, world):
    assert client.get("/admin/reports", params={"start": START, "end": END}).status_code == 401
    staff = bearer(login(client, clock, make_staff(db, settings, role="staff")))
    response = client.get("/admin/reports", params={"start": START, "end": END}, headers=staff)
    assert response.status_code == 403


def test_a_bad_period_is_refused(client, admin):
    for params in ({"start": END, "end": START}, {"start": "nope", "end": END}, {"start": START}):
        assert client.get("/admin/reports", params=params, headers=admin).status_code == 422


def _turn(route="reply", handoff=None, outcomes=()):
    return TurnResult(
        reply="",
        route=route,
        ui=[],
        pending_action=None,
        handoff=handoff,
        rejections=[],
        calls=[],
        delegations=0,
        outcomes=list(outcomes),
    )


def test_turn_outcome_maps_a_turn_to_a_goal_and_a_handoff_kind():
    assert turn_outcome(_turn("faq", outcomes=[("faq", "done")]), urgent=False) == ("faq", None)
    assert turn_outcome(_turn("faq", outcomes=[("faq", "failed")]), urgent=False) == (None, None)
    assert turn_outcome(_turn("reply"), urgent=False) == (None, None)
    complaint = _turn("handoff", handoff={"reason_code": "complaint"})
    assert turn_outcome(complaint, urgent=False) == (None, "other")
    asked = _turn("handoff", handoff={"reason_code": "patient_request"})
    assert turn_outcome(asked, urgent=False) == (None, "patient_requested")
    assert turn_outcome(None, urgent=True) == (None, "urgent")
