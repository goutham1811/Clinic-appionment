"""Issue 174: GET /admin/audit, the audit log an admin may read (stories 60 and 142).

The route serves configuration changes (admin, staff schedule and agent rollout changes) and
staff-account events only, by exact action name.
Every other row family can point at a patient (account, profile and appointment ids, phone
digits, a typed reason), so it is never served, and neither is a name nobody has reviewed yet
(STF-08, STF-16). Names, phones and texts here are invented. Assertions on secrets and patient
values compare labels, so a failure never prints the value itself.
"""

from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.audit import ADMIN_VISIBLE_ACTIONS, write_audit
from tests.auth_helpers import bearer as patient_bearer
from tests.auth_helpers import login as patient_login
from tests.auth_helpers import phone
from tests.factories import (
    make_account,
    make_appointment,
    make_branch,
    make_doctor,
    make_service,
    make_shift,
    make_specialty,
)
from tests.staff_helpers import (
    WRONG_PASSWORD,
    attempt_login,
    audit_rows,
    bearer,
    fail_logins,
    login,
    make_staff,
)
from tests.test_admin_config import call, create_branch, new_clinic, ok

PATH = "/admin/audit"
ENTRY_KEYS = {"id", "at", "actor", "action", "entity", "entity_id", "before", "after"}
START = datetime(2026, 3, 2, 3, 30, tzinfo=UTC)  # the test clock's first instant

# Spelled out here on purpose and compared with the app's list: serving one more action has to
# change this list too, after someone has checked that its rows cannot hold patient data.
SERVED = {
    "admin.branch.create",
    "admin.branch.update",
    "admin.branch.activate",
    "admin.branch.deactivate",
    "admin.shift.create",
    "admin.shift.update",
    "admin.service.create",
    "admin.service.update",
    "admin.doctor_service.set",
    "admin.doctor_service.unassign",
    "admin.doctor.create",
    "admin.doctor.update",
    "admin.policy.create",
    "admin.policy.update",
    "admin.retention.update",
    "admin.user.create",
    "admin.user.update",
    "doctor.shift_changed",
    "working_hours.changed",
    "time_off.created",
    "time_off.removed",
    "rollout.canary",
    "rollout.promote",
    "rollout.rollback",
    "rollout.disable",
    "rollout.enable",
    "staff.login",
    "staff.logout",
    "staff.account_locked",
    "staff.unlock",
    "staff.break_glass_unlock",
}
# One or more of every other family the backend writes today, then names it does not write yet.
NOT_SERVED = [
    "account.phone_changed",
    "account.deletion_requested",
    "account.walk_in_claimed",
    "walk_in.created",
    "privacy.break_glass_access",
    "appointment.cancelled",
    "appointment.cancelled_by_staff",
    "appointment.moved_by_staff",
    "appointment.no_show",
    "appointment.completed",
    "appointment.rescheduled",
    "booking.confirmed",
    "booking.created_by_staff",
    "hold.discarded",
    "reschedule.discarded",
    "cancel.discarded",
    "waitlist.joined",
    "handoff.create",
    "handoff.staff_reply",
    "handoff.staff_view",
    "consent.sms_given",
    "rollout.state_unreadable",
    "rollout.something_new",
    "time_off.something_new",
    "working_hours.something_new",
    "doctor.something_new",
    "admin.patient.export",
    "admin.branch.create_from_patient",
    "staff.login_for_patient",
    "staff.something_new",
    "ADMIN.BRANCH.CREATE",
]


class SignedInAdmin:
    """The default repr hides the token and TOTP secret, which pytest would print on a failure."""

    def __init__(self, user, headers):
        self.user, self.headers = user, headers


@pytest.fixture
def admin(client, db, settings, clock):
    user = make_staff(db, settings, role="admin")
    return SignedInAdmin(user, bearer(login(client, clock, user)))


def status(client, headers=None, params=None) -> int:
    """Called on its own line, so a failed assertion does not print the headers."""
    return client.get(PATH, params=params, headers=headers).status_code


@pytest.fixture
def base(db):
    with db.begin() as conn:
        return SimpleNamespace(specialty=make_specialty(conn, "General"))


def page(client, admin, **params) -> dict:
    response = client.get(PATH, params=params, headers=admin.headers)
    body = ok(response)
    assert set(body) == {"entries", "next_before"}
    for entry in body["entries"]:
        assert set(entry) == ENTRY_KEYS
    return body


def entries(client, admin, **params) -> list[dict]:
    return page(client, admin, **params)["entries"]


def write(db, action, *, at=START, actor="user:900", entity="thing", entity_id=1, **values):
    with db.begin() as conn:
        write_audit(
            conn, actor=actor, action=action, entity=entity, entity_id=entity_id, at=at, **values
        )


def present(haystack: str, values: dict[str, str]) -> list[str]:
    """The labels of the values found, never the values."""
    return [label for label, value in values.items() if value in haystack]


# ---- who can read it ----


def test_the_route_refuses_unauthenticated_and_other_roles(client, db, settings, clock, sms):
    made_up = {"Authorization": "Bearer not-a-real-session-token"}
    patient = patient_bearer(patient_login(client, sms, phone(174)))
    signed_out = [status(client, headers) for headers in (None, made_up, patient)]
    assert signed_out == [401, 401, 401]
    for role in ("staff", "privacy_officer", "agent_operator"):
        user = make_staff(db, settings, role=role)
        refused = client.get(PATH, headers=bearer(login(client, clock, user)))
        assert refused.status_code == 403
        assert "entries" not in refused.json()


# ---- what an entry says ----


def test_a_config_change_shows_actor_action_object_and_values_as_stored(client, db, admin):
    branch = create_branch(client, admin)
    ok(call(client, admin, "PATCH", f"/admin/branches/{branch['id']}", {"name": "Renamed Branch"}))

    (entry,) = entries(client, admin, action="admin.branch.update")
    (stored,) = audit_rows(db, "admin.branch.update")
    assert entry["actor"] == f"user:{admin.user.id}"
    assert (entry["entity"], entry["entity_id"]) == ("branch", str(branch["id"]))
    assert entry["before"] == stored.before and entry["before"]["name"] == branch["name"]
    assert entry["after"] == stored.after and entry["after"]["name"] == "Renamed Branch"
    assert entry["at"] == "2026-03-02T03:30:00Z"


def test_every_login_attempt_shows_the_account_and_the_outcome(client, db, settings, clock, admin):
    user = make_staff(db, settings)
    attempt_login(client, clock, user, password=WRONG_PASSWORD)
    login(client, clock, user)
    attempt_login(client, clock, user, email="nobody@example.invalid")

    unknown, good, bad = entries(client, admin, action="staff.login")[:3]
    assert (bad["actor"], bad["entity_id"]) == (f"user:{user.id}", str(user.id))
    assert bad["after"] == {"result": "failed", "reason": "bad_password"}
    assert (good["actor"], good["entity_id"]) == (f"user:{user.id}", str(user.id))
    assert good["after"] == {"result": "success"}
    assert (unknown["actor"], unknown["entity_id"]) == ("unknown", None)
    assert unknown["after"] == {"result": "failed", "reason": "unknown_account"}


def test_login_entries_hold_no_hash_of_an_address_or_an_email(client, db, settings, clock, admin):
    user = make_staff(db, settings)
    attempt_login(client, clock, user, email="nobody@example.invalid")
    attempt_login(client, clock, user, email="somebody@example.invalid")
    login(client, clock, user)

    stored = audit_rows(db, "staff.login")
    hashed_actors = [row.actor for row in stored if row.actor.startswith("unknown:")]
    assert len(set(hashed_actors)) == 2  # both hashes stay in the log itself
    assert all(row.after["ip_hash"] for row in stored)

    response = client.get(PATH, params={"limit": 100}, headers=admin.headers)
    assert response.status_code == 200
    hashes = {f"email hash {n}": a.removeprefix("unknown:") for n, a in enumerate(hashed_actors)}
    hashes |= {f"IP hash {n}": row.after["ip_hash"] for n, row in enumerate(stored)}
    assert present(response.text, {**hashes, "IP hash field": "ip_hash"}) == []

    # The filter takes the label that is served, and does not confirm a hash.
    by_label = entries(client, admin, actor="unknown")
    assert [e["after"]["reason"] for e in by_label] == ["unknown_account"] * 2
    assert len(entries(client, admin, actor=hashed_actors[0])) == 0


def test_no_entry_holds_a_credential(client, db, settings, clock, admin):
    user = make_staff(db, settings)
    attempt_login(client, clock, user, password=WRONG_PASSWORD)
    session = login(client, clock, user)
    logout = client.post("/staff/auth/logout", headers=bearer(session))
    assert logout.status_code == 204
    created = ok(
        call(
            client,
            admin,
            "POST",
            "/admin/users",
            {"role": "admin", "email": "second.admin@example.invalid", "password": user.password},
        ),
        201,
    )
    response = client.get(PATH, headers=admin.headers)
    assert response.status_code == 200
    secrets = {
        "password": user.password,
        "wrong password": WRONG_PASSWORD,
        "staff TOTP secret": user.totp_secret,
        "admin TOTP secret": admin.user.totp_secret,
        "new account TOTP secret": created["totp_secret"],
        "session token": session["session_token"],
        "admin session": admin.headers["Authorization"].removeprefix("Bearer "),
        "staff email": user.email,
        "new account email": "second.admin@example.invalid",
    }
    assert present(response.text, secrets) == []


# ---- what is never served ----


def test_the_served_actions_are_exactly_the_reviewed_list():
    assert set(ADMIN_VISIBLE_ACTIONS) == SERVED


def test_a_row_type_outside_the_reviewed_list_never_appears(client, db, admin):
    for action in [*sorted(SERVED), *NOT_SERVED]:
        write(db, action, after={"marker": action})

    got = entries(client, admin, limit=100)
    assert {entry["action"] for entry in got} == SERVED
    for action in NOT_SERVED:  # asking for it by name does not bring it out either
        assert entries(client, admin, action=action) == []
    for family in ("account", "privacy", "appointment", "handoff", "admin.patient", "%", "_"):
        assert entries(client, admin, action=family) == []
    assert {e["action"] for e in entries(client, admin, actor="user:900", limit=100)} == SERVED


def test_real_patient_and_staff_actions_expose_no_patient_data(
    client, db, settings, clock, admin, base
):
    """Rows the app itself writes, not rows this test invents."""
    patient_phone, new_phone = phone(611), phone(622)
    typed = "Complaint from the patient about a cancelled visit"
    time_off_reason = "Covering for Test Patient at home"
    new_clinic(client, admin, base)
    with db.begin() as conn:
        account, profile = make_account(conn, patient_phone)
        branch = make_branch(conn, "Riverside Branch")
        service = make_service(conn, base.specialty)
        doctor = make_doctor(
            conn,
            branch_id=branch,
            specialty_id=base.specialty,
            shift_id=make_shift(conn, "Day", time(6, 0), time(14, 0)),
            service_ids=[service],
        )
        evening = make_shift(conn, "Evening", time(14, 0), time(22, 0))
        # Ids far from any staff or configuration id, so finding one can only be a leak.
        conn.execute(text("ALTER SEQUENCE appointments_id_seq RESTART WITH 7654321"))
        appointment = make_appointment(
            conn,
            account_id=account,
            profile_id=profile,
            doctor_id=doctor,
            service_id=service,
            branch_id=branch,
            start_at=datetime(2026, 3, 4, 4, 30, tzinfo=UTC),
        )
    desk_user = make_staff(db, settings, branch_id=branch)
    desk = bearer(login(client, clock, desk_user))
    ok(client.post(f"/staff/appointments/{appointment}/cancel", headers=desk))
    changed = {"phone": new_phone, "in_person_check": True}
    ok(client.post(f"/staff/accounts/{account}/phone", json=changed, headers=desk))
    walk_in = {"name": "Walk In Person", "date_of_birth": "1990-01-01"}
    ok(client.post("/staff/walk-ins", json=walk_in, headers=desk), 201)
    schedule = f"/staff/doctors/{doctor}"
    away = {
        "start_at": "2026-03-05T04:30:00Z",
        "end_at": "2026-03-05T06:30:00Z",
        "reason": time_off_reason,
    }
    time_off = ok(client.post(f"{schedule}/time-off", json=away, headers=desk), 201)["id"]
    removed = client.delete(f"{schedule}/time-off/{time_off}", headers=desk)
    assert removed.status_code == 204
    hours = {"hours": [{"weekday": 2, "start_time": "07:00", "end_time": "12:00"}]}
    ok(client.put(f"{schedule}/working-hours", json=hours, headers=desk))
    ok(client.put(f"{schedule}/shift", json={"shift_id": evening}, headers=desk))
    operator_user = make_staff(db, settings, role="agent_operator")
    operator = bearer(login(client, clock, operator_user))
    ok(client.post("/admin/agent-rollout/faq/disable", headers=operator))
    officer = bearer(login(client, clock, make_staff(db, settings, role="privacy_officer")))
    url = f"/privacy/break-glass/profiles/{profile}"
    ok(client.post(url, json={"reason": typed}, headers=officer))

    stored = {row.action for row in audit_rows(db)}
    patient_actions = {
        "appointment.cancelled_by_staff",
        "account.phone_changed",
        "walk_in.created",
        "privacy.break_glass_access",
    }
    assert patient_actions <= stored  # the rows are there to leak

    response = client.get(PATH, params={"limit": 100}, headers=admin.headers)
    got = ok(response)["entries"]
    assert {e["action"] for e in got} <= SERVED
    assert {"admin.doctor.create", "staff.login"} <= {e["action"] for e in got}
    by_action = {e["action"]: e for e in got}
    desk_actor, operator_actor = f"user:{desk_user.id}", f"user:{operator_user.id}"
    expected = {
        "time_off.created": (desk_actor, "time_off", str(time_off)),
        "time_off.removed": (desk_actor, "time_off", str(time_off)),
        "working_hours.changed": (desk_actor, "doctor", str(doctor)),
        "doctor.shift_changed": (desk_actor, "doctor", str(doctor)),
        "rollout.disable": (operator_actor, "agent_rollout", "faq"),
    }
    assert expected.keys() <= by_action.keys()
    for action, who_and_what in expected.items():
        entry = by_action[action]
        assert (entry["actor"], entry["entity"], entry["entity_id"]) == who_and_what
    assert by_action["working_hours.changed"]["after"] == {"2": "07:00-12:00"}
    assert by_action["doctor.shift_changed"]["after"] == {"shift_id": evening}
    assert by_action["rollout.disable"]["before"]["disabled"] is False
    assert by_action["rollout.disable"]["after"]["disabled"] is True
    values = {
        "patient name": "Test Patient",
        "walk-in name": "Walk In Person",
        "old phone": patient_phone,
        "new phone": new_phone,
        "typed reason": typed,
        "time-off reason": time_off_reason,
        "appointment id": str(appointment),
    }
    assert present(response.text, values) == []
    words = ("patient", "profile", "appointment", "account", "message", "digits", "last4")
    for entry in got:
        keys = {*entry, *(entry["before"] or {}), *(entry["after"] or {})}
        keys -= {"appointment_type"}  # a service's kind of visit, set by an admin
        assert [key for key in keys if any(word in key for word in words)] == []
        assert entry["entity"] in {
            "branch",
            "shift",
            "service",
            "doctor",
            "doctor_service",
            "policy",
            "user",
            "time_off",
            "agent_rollout",
        }


def test_the_typed_reason_of_a_break_glass_unlock_is_left_out(client, db, settings, clock, admin):
    officer = make_staff(db, settings, role="privacy_officer")
    fail_logins(client, clock, admin.user, 5)
    typed = "Only admin locked out, asked by Test Patient on +910000000633"
    unlocked = client.post(
        f"/staff/users/{admin.user.id}/break-glass-unlock",
        json={"reason": typed},
        headers=bearer(login(client, clock, officer)),
    )
    assert unlocked.status_code == 200
    (stored,) = audit_rows(db, "staff.break_glass_unlock")
    assert "reason" in stored.after  # still in the log for whoever may read it

    clock.advance(seconds=30)  # a TOTP code works once
    again = bearer(login(client, clock, admin.user))
    response = client.get(PATH, headers=again)
    (entry,) = [e for e in ok(response)["entries"] if e["action"] == "staff.break_glass_unlock"]
    assert entry["actor"] == f"user:{officer.id}" and entry["entity_id"] == str(admin.user.id)
    assert entry["after"] == {"failed_logins": 0, "locked_until": None}
    assert present(response.text, {"typed reason": typed, "phone": "+910000000633"}) == []


# ---- order, filters and paging ----


def test_entries_come_newest_first_and_ties_go_to_the_later_write(client, db, admin):
    for key, minutes in (("late", 9), ("early", 1), ("tie-1", 5), ("tie-2", 5)):
        write(db, "admin.policy.update", at=START + timedelta(minutes=minutes), entity_id=key)
    got = entries(client, admin, action="admin.policy")
    assert [e["entity_id"] for e in got] == ["late", "tie-2", "tie-1", "early"]


def test_the_date_range_includes_its_start_and_excludes_its_end(client, db, admin):
    for day in range(4):
        write(db, "admin.shift.update", at=START + timedelta(days=day), entity_id=day)

    def days(**params):
        got = entries(client, admin, action="admin.shift", **params)
        return [int(e["entity_id"]) for e in got]

    first, last = START + timedelta(days=1), START + timedelta(days=3)
    assert days(start=first.isoformat(), end=last.isoformat()) == [2, 1]
    assert days(start=first.isoformat()) == [3, 2, 1]
    assert days(end=last.isoformat()) == [2, 1, 0]
    assert days(start="2026-03-03T09:00:00+05:30", end="2026-03-03T09:00:01+05:30") == [1]


def test_the_action_filter_is_a_prefix_and_the_actor_filter_is_exact(client, db, admin):
    write(db, "admin.doctor.update", actor="user:90", entity_id="a")
    write(db, "admin.doctor_service.set", actor="user:900", entity_id="b")
    write(db, "admin.branch.update", actor="user:90", entity_id="c")

    def ids(**params):
        return [e["entity_id"] for e in entries(client, admin, **params)]

    assert ids(action="admin.doctor") == ["b", "a"]
    assert ids(action="admin.doctor.") == ["a"]
    assert ids(action="admin.") == ["c", "b", "a"]
    assert ids(actor="user:90") == ["c", "a"]
    assert ids(actor="user:90", action="admin.doctor") == ["a"]
    assert ids(actor="user:9") == []


def test_paging_reaches_every_entry_once_while_new_ones_arrive(client, db, admin):
    for n in range(7):  # pairs share an instant, so a page can end between equal times
        write(db, "admin.service.update", at=START + timedelta(minutes=n // 2), entity_id=n)
        write(db, "appointment.cancelled", at=START + timedelta(minutes=n // 2), entity_id=n)

    seen, cursor, pages = [], {}, 0
    while True:
        got = page(client, admin, action="admin.service", limit=3, **cursor)
        seen += [int(e["entity_id"]) for e in got["entries"]]
        pages += 1
        write(db, "admin.service.update", at=START + timedelta(hours=pages), entity_id=99)
        if got["next_before"] is None:
            break
        assert len(got["entries"]) == 3
        cursor = {"before": got["next_before"]}
    assert seen == [6, 5, 4, 3, 2, 1, 0]
    assert pages == 3


def test_a_full_last_page_says_there_is_no_next(client, db, admin):
    for n in range(4):
        write(db, "admin.service.update", entity_id=n)
    first = page(client, admin, action="admin.service", limit=2)
    last = page(client, admin, action="admin.service", limit=2, before=first["next_before"])
    assert len(last["entries"]) == 2 and last["next_before"] is None


def test_a_page_is_capped(client, db, admin):
    for n in range(101):
        write(db, "admin.service.update", entity_id=n)
    assert len(entries(client, admin)) == 50
    capped = page(client, admin, limit=100)
    assert len(capped["entries"]) == 100 and capped["next_before"] is not None


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 101},
        {"limit": 0},
        {"before": 0},
        {"before": 2**63},
        {"start": "2026-03-02"},  # a day in which timezone?
        {"start": "2026-03-02T09:00:00"},
        {"start": "2026-03-03T00:00:00Z", "end": "2026-03-02T00:00:00Z"},
        {"start": "2026-03-03T00:00:00Z", "end": "2026-03-03T00:00:00Z"},
        {"actor": "user:\x00"},
        {"actor": "x" * 101},
        {"action": "x" * 101},
        {"action": "admin.\x00"},
    ],
)
def test_bad_filters_are_refused(client, admin, params):
    got = status(client, admin.headers, params)
    assert got == 422


def test_reading_the_log_writes_nothing(client, db, admin):
    write(db, "admin.branch.update")
    before = len(audit_rows(db))
    for _ in range(2):
        entries(client, admin)
    assert len(audit_rows(db)) == before
