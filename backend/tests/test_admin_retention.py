"""Issue 175: GET /admin/retention and PUT /admin/retention/{data_class} (stories 134 and 52).

An admin reads how long each class of data is kept and changes a period. The change is audited,
deletes nothing itself, and is followed by the next retention run (PRV-04). Synthetic data only.
"""

import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.jobs import retention
from app.jobs.retention import run_retention
from tests.auth_helpers import bearer as patient_bearer
from tests.auth_helpers import login as patient_login
from tests.auth_helpers import phone
from tests.staff_helpers import audit_rows, bearer, login, make_staff
from tests.test_retention import add_appointments, count, set_keep_days

PATH = "/admin/retention"
DEFAULTS = {
    "chat_transcript": 90,
    "memory_fact": None,
    "appointment_record": 1095,
    "audit_log": 1095,
    "handoff_text": 90,
    "handoff_metadata": 1095,
    "otp_request_log": 30,
    "operational_record": 1095,
    "expired_pending_action": 1,
    "expired_waitlist_entry": 30,
}


@pytest.fixture
def admin(client, db, settings, clock):
    user = make_staff(db, settings, role="admin")
    return SimpleNamespace(user=user, headers=bearer(login(client, clock, user)))


def periods(client, admin) -> dict[str, int | None]:
    response = client.get(PATH, headers=admin.headers)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"retention"}
    return {row["data_class"]: row["keep_days"] for row in response.json()["retention"]}


def put(client, admin, data_class, body):
    return client.put(f"{PATH}/{data_class}", json=body, headers=admin.headers)


def change(client, admin, data_class, keep_days) -> dict:
    response = put(client, admin, data_class, {"keep_days": keep_days})
    assert response.status_code == 200, response.text
    return response.json()


def assert_nothing_changed(client, db, admin, expected=DEFAULTS):
    assert periods(client, admin) == expected
    assert audit_rows(db, "admin.retention.update") == []


# ---- who can reach the routes ----


def test_the_routes_refuse_unauthenticated_and_other_roles(client, db, settings, clock, sms, admin):
    def statuses(headers=None):
        return [
            client.get(PATH, headers=headers).status_code,
            client.put(
                f"{PATH}/chat_transcript", json={"keep_days": 30}, headers=headers
            ).status_code,
        ]

    made_up = {"Authorization": "Bearer not-a-real-session-token"}
    patient = patient_bearer(patient_login(client, sms, phone(175)))
    signed_out = [statuses(headers) for headers in (None, made_up, patient)]
    assert signed_out == [[401, 401]] * 3
    for role in ("staff", "privacy_officer", "agent_operator"):
        user = make_staff(db, settings, role=role)
        refused = statuses(bearer(login(client, clock, user)))
        assert refused == [403, 403], role
    assert_nothing_changed(client, db, admin)


# ---- reading and changing ----


def test_the_list_holds_every_data_class_with_its_period_or_null(client, admin):
    assert periods(client, admin) == DEFAULTS


def editable(client, admin) -> dict[str, bool]:
    listed = client.get(PATH, headers=admin.headers).json()["retention"]
    return {row["data_class"]: row["editable"] for row in listed}


def test_the_list_says_which_classes_can_be_given_a_period(client, admin):
    assert editable(client, admin) == {c: c != "memory_fact" for c in DEFAULTS}


def test_a_class_the_job_has_no_purger_for_is_listed_as_not_editable(client, admin, monkeypatch):
    monkeypatch.delitem(retention.PURGERS, "chat_transcript")
    fixed = {"chat_transcript", "memory_fact"}
    assert editable(client, admin) == {c: c not in fixed for c in DEFAULTS}


def test_a_class_kept_until_deleted_is_not_editable_even_with_a_period_in_the_table(
    client, db, admin
):
    set_keep_days(db, "memory_fact", 30)
    assert editable(client, admin)["memory_fact"] is False


def test_a_class_with_no_limit_yet_is_still_editable(client, db, admin):
    set_keep_days(db, "operational_record", None)
    assert editable(client, admin)["operational_record"] is True


def test_the_flag_agrees_with_what_a_change_is_answered(client, admin, monkeypatch):
    monkeypatch.delitem(retention.PURGERS, "audit_log")
    current = {**DEFAULTS, "memory_fact": 30}  # the period it has: an accepted one changes nothing
    accepted = {
        c: put(client, admin, c, {"keep_days": days}).status_code == 200
        for c, days in current.items()
    }
    assert accepted == editable(client, admin)


def test_a_longer_period_is_saved_and_not_flagged_as_shortened(client, db, admin):
    changed = change(client, admin, "chat_transcript", 120)
    assert changed == {
        "data_class": "chat_transcript",
        "keep_days": 120,
        "shortened": False,
        "message": None,
    }
    assert periods(client, admin) == {**DEFAULTS, "chat_transcript": 120}


def test_a_shortened_period_is_said_plainly(client, admin):
    changed = change(client, admin, "chat_transcript", 30)
    assert (changed["keep_days"], changed["shortened"]) == (30, True)
    assert changed["message"] == (
        "The period was shortened from 90 to 30 days. Nothing was deleted now; the next "
        "retention run deletes what is past the new period."
    )


def test_a_first_period_on_a_class_kept_without_one_counts_as_shortened(client, db, admin):
    set_keep_days(db, "operational_record", None)
    changed = change(client, admin, "operational_record", 3650)
    assert changed["shortened"] is True
    assert "from no limit to 3650 days" in changed["message"]


def test_a_change_is_audited_with_before_and_after(client, db, admin, clock):
    change(client, admin, "handoff_text", 60)
    (row,) = audit_rows(db, "admin.retention.update")
    assert row.actor == f"user:{admin.user.id}"
    assert (row.entity, row.entity_id) == ("retention", "handoff_text")
    assert (row.before, row.after) == ({"keep_days": 90}, {"keep_days": 60})

    served = client.get(
        "/admin/audit", params={"action": "admin.retention"}, headers=admin.headers
    ).json()["entries"]
    assert [(e["entity_id"], e["before"], e["after"]) for e in served] == [
        ("handoff_text", {"keep_days": 90}, {"keep_days": 60})
    ]


def test_saving_the_current_period_changes_nothing_and_is_not_audited(client, db, admin):
    assert change(client, admin, "chat_transcript", 90)["shortened"] is False
    assert_nothing_changed(client, db, admin)


# ---- refusals ----


@pytest.mark.parametrize(
    "keep_days", [0, -1, 3651, 10**30, 30.5, 30.0, "30", "thirty", True, None, [30]]
)
def test_a_period_that_is_not_a_whole_number_in_range_is_refused(client, db, admin, keep_days):
    response = put(client, admin, "chat_transcript", {"keep_days": keep_days})
    assert response.status_code == 422, response.text
    assert response.json()["detail"][0]["loc"] == ["body", "keep_days"]
    assert_nothing_changed(client, db, admin)


@pytest.mark.parametrize("body", [{}, {"keep_days": 30, "data_class": "audit_log"}])
def test_a_missing_or_extra_field_is_refused(client, db, admin, body):
    assert put(client, admin, "chat_transcript", body).status_code == 422
    assert_nothing_changed(client, db, admin)


@pytest.mark.parametrize("keep_days", [1, 3650])
def test_the_bounds_themselves_are_accepted(client, admin, keep_days):
    assert change(client, admin, "chat_transcript", keep_days)["keep_days"] == keep_days


def test_an_unknown_data_class_is_refused_and_not_added(client, db, admin):
    response = put(client, admin, "no_such_class", {"keep_days": 30})
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"
    assert_nothing_changed(client, db, admin)


def test_memory_facts_cannot_be_given_a_period(client, db, admin):
    response = put(client, admin, "memory_fact", {"keep_days": 365})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "kept_until_deleted"
    assert_nothing_changed(client, db, admin)


def test_a_class_the_job_has_no_purger_for_cannot_be_given_a_period(client, db, admin, monkeypatch):
    monkeypatch.delitem(retention.PURGERS, "chat_transcript")
    response = put(client, admin, "chat_transcript", {"keep_days": 30})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "retention_not_enforced"
    assert_nothing_changed(client, db, admin)


# ---- handoff text goes with its ticket, so it cannot be kept longer than the ticket ----


@pytest.mark.parametrize(
    ("data_class", "keep_days"), [("handoff_text", 1500), ("handoff_metadata", 30)]
)
def test_handoff_text_cannot_be_kept_longer_than_its_ticket(
    client, db, admin, data_class, keep_days
):
    response = put(client, admin, data_class, {"keep_days": keep_days})
    assert response.status_code == 409, response.text
    assert response.json()["detail"]["code"] == "handoff_text_outlives_metadata"
    assert_nothing_changed(client, db, admin)


@pytest.mark.parametrize(
    ("data_class", "keep_days"), [("handoff_text", 1095), ("handoff_metadata", 90)]
)
def test_handoff_text_and_its_ticket_can_be_kept_equally_long(client, admin, data_class, keep_days):
    change(client, admin, data_class, keep_days)
    assert periods(client, admin) == {**DEFAULTS, data_class: keep_days}


def test_handoff_text_kept_without_limit_outlives_any_ticket_period(client, db, admin):
    set_keep_days(db, "handoff_text", None)
    response = put(client, admin, "handoff_metadata", {"keep_days": 3650})
    assert response.status_code == 409, response.text
    assert_nothing_changed(client, db, admin, {**DEFAULTS, "handoff_text": None})


def test_handoff_text_can_take_any_period_while_tickets_are_kept_without_limit(client, db, admin):
    set_keep_days(db, "handoff_metadata", None)
    assert change(client, admin, "handoff_text", 3650)["keep_days"] == 3650


def test_two_handoff_changes_at_once_cannot_both_pass_the_check(client, db, admin):
    """Each is fine alone; together they would keep text 500 days in a ticket kept 100."""
    waiting = (
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
        "AND wait_event_type = 'Lock'"
    )
    with ThreadPoolExecutor(2) as pool:
        with db.begin() as holder:
            holder.execute(text("SELECT 1 FROM retention ORDER BY id FOR UPDATE"))
            changes = [
                pool.submit(put, client, admin, data_class, {"keep_days": keep_days})
                for data_class, keep_days in (("handoff_text", 500), ("handoff_metadata", 100))
            ]
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                with db.connect() as conn:
                    if conn.execute(text(waiting)).scalar_one() == 2:
                        break
                time.sleep(0.01)
            else:
                pytest.fail("the two changes never waited for the rows")
        statuses = sorted(change.result(timeout=10).status_code for change in changes)
    assert statuses == [200, 409]
    kept = periods(client, admin)
    assert kept["handoff_text"] <= kept["handoff_metadata"]
    assert len(audit_rows(db, "admin.retention.update")) == 1


# ---- PRV-04: the job follows the new value ----


def test_prv_04_a_change_deletes_nothing_until_the_next_run_follows_it(
    client, seeded_db, admin, clock
):
    add_appointments(seeded_db, clock, ages_in_days=[400, 100, 20])
    assert run_retention(seeded_db, clock.now())["appointment_record"] == 0

    assert change(client, admin, "appointment_record", 365)["shortened"] is True
    assert count(seeded_db, "appointments") == 3  # nothing goes at the time of the change

    assert run_retention(seeded_db, clock.now())["appointment_record"] == 1  # the 400-day one
    change(client, admin, "appointment_record", 30)
    assert run_retention(seeded_db, clock.now())["appointment_record"] == 1  # the 100-day one
    assert count(seeded_db, "appointments") == 1


def test_a_lengthened_period_keeps_what_the_old_one_would_have_deleted(
    client, seeded_db, admin, clock
):
    add_appointments(seeded_db, clock, ages_in_days=[1200])
    change(client, admin, "appointment_record", 1300)
    assert run_retention(seeded_db, clock.now())["appointment_record"] == 0
    with seeded_db.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM appointments")).scalar_one() == 1
