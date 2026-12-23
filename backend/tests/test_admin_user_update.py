"""Issue 187: an admin changes a staff or admin account's role and whether it is active with
PATCH /admin/users/{user_id} (story 134).

An admin never changes their own role or active state, and the last active admin is never removed.
Turning an account off signs it out everywhere. Only the role, the branch that follows from it and
the active state are audited. Emails and passwords are invented, and no assertion prints a login's
answer.
"""

import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from tests.factories import make_account, make_branch
from tests.staff_helpers import (
    attempt_login,
    audit_rows,
    bearer,
    fail_logins,
    login,
    make_staff,
    user_row,
)
from tests.test_admin_config import call, ok

UNKNOWN = 999_999


@pytest.fixture
def admin(client, db, settings, clock):
    user = make_staff(db, settings, role="admin")
    return SimpleNamespace(user=user, headers=bearer(login(client, clock, user)))


@pytest.fixture
def desk(db, settings):
    return make_staff(db, settings, role="staff")


@pytest.fixture
def second_admin(db, settings):
    return make_staff(db, settings, role="admin")


@pytest.fixture
def branch(db):
    with db.begin() as conn:
        return make_branch(conn, "Second Sample Branch")


def patch(client, admin, user_id, **body):
    return call(client, admin, "PATCH", f"/admin/users/{user_id}", body)


def refused(response, status, code) -> dict:
    assert response.status_code == status, response.text
    body = response.json()["detail"]
    assert body["code"] == code
    assert set(body) == {"code", "message"}
    return body


def updates(db):
    return audit_rows(db, "admin.user.update")


def stored(db, user_id) -> dict:
    """The whole row, so a test can show that nothing else in it changed. Compare it with
    ``differences``, which gives column names only: the row holds a password hash."""
    with db.connect() as conn:
        row = conn.execute(text("SELECT * FROM users WHERE id = :i"), {"i": user_id})
        return dict(row.mappings().one())


def differences(before: dict, after: dict) -> set[str]:
    return {name for name in before if before[name] != after[name]}


def sessions(db, user_id) -> int:
    with db.connect() as conn:
        return conn.execute(
            text("SELECT count(*) FROM staff_sessions WHERE user_id = :i"), {"i": user_id}
        ).scalar_one()


def listed(client, admin, user_id) -> dict:
    users = ok(call(client, admin, "GET", "/admin/users"))["users"]
    return next(row for row in users if row["id"] == user_id)


# ---- who can call it, and on whom ----


def test_a_user_change_is_refused_to_unauthenticated_and_other_roles(
    client, db, settings, clock, desk
):
    body = {"active": False}
    path = f"/admin/users/{desk.id}"
    assert client.patch(path, json=body).status_code == 401
    for role in ("staff", "privacy_officer", "agent_operator"):
        user = make_staff(db, settings, role=role)
        headers = bearer(login(client, clock, user))
        assert client.patch(path, json=body, headers=headers).status_code == 403
    assert stored(db, desk.id)["active"] is True
    assert updates(db) == []


def test_an_unknown_user_is_not_found(client, db, admin):
    refused(patch(client, admin, UNKNOWN, active=False), 404, "not_found")
    assert updates(db) == []


@pytest.mark.parametrize("role", ["privacy_officer", "agent_operator"])
def test_an_account_of_another_role_is_not_found(client, db, settings, admin, role):
    user = make_staff(db, settings, role=role)
    before = stored(db, user.id)
    refused(patch(client, admin, user.id, active=False), 404, "not_found")
    refused(patch(client, admin, user.id, role="admin"), 404, "not_found")
    assert differences(before, stored(db, user.id)) == set()


def test_a_patient_is_not_found_and_the_answer_says_nothing_about_them(client, db, admin):
    with db.begin() as conn:
        make_account(conn)
        patient_id = conn.execute(text("SELECT id FROM users WHERE role = 'patient'")).scalar_one()
    known = refused(patch(client, admin, patient_id, active=False), 404, "not_found")
    unknown = refused(patch(client, admin, UNKNOWN, active=False), 404, "not_found")
    assert known["message"].replace(str(patient_id), "") == unknown["message"].replace(
        str(UNKNOWN), ""
    )


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"role": None},
        {"active": None},
        {"role": "privacy_officer"},
        {"role": "agent_operator"},
        {"role": "patient"},
        {"role": "doctor"},
        {"branch_id": 1},
        {"active": True, "branch_id": 1},
        {"role": "admin", "branch_id": 1},
        {"name": "Another Name"},
        {"active": False, "email": "other@example.invalid"},
    ],
)
def test_a_body_the_route_does_not_take_is_refused(client, db, admin, desk, body):
    before = stored(db, desk.id)
    assert patch(client, admin, desk.id, **body).status_code == 422
    assert differences(before, stored(db, desk.id)) == set()
    assert updates(db) == []


# ---- the active state ----


def test_deactivating_signs_the_user_out_everywhere_and_refuses_a_new_sign_in(
    client, db, clock, admin, desk
):
    first = bearer(login(client, clock, desk))
    clock.advance(minutes=1)
    second = bearer(login(client, clock, desk))
    assert sessions(db, desk.id) == 2
    for headers in (first, second):
        assert client.get("/staff/auth/session", headers=headers).status_code == 200

    assert ok(patch(client, admin, desk.id, active=False))["active"] is False

    assert sessions(db, desk.id) == 0
    for headers in (first, second):
        assert client.get("/staff/auth/session", headers=headers).status_code == 401
    # The admin who made the change stays signed in.
    assert sessions(db, admin.user.id) == 1

    clock.advance(minutes=1)
    refusal = attempt_login(client, clock, desk)
    wrong = attempt_login(client, clock, desk, password="not the right password at all")
    unknown = attempt_login(client, clock, desk, email="nobody@example.invalid")
    assert (refusal.status_code, wrong.status_code, unknown.status_code) == (401, 401, 401)
    same = refusal.json() == wrong.json() == unknown.json()
    assert same
    assert sessions(db, desk.id) == 0


def test_a_sign_in_to_an_inactive_account_is_audited_and_never_counts_or_locks(
    client, db, clock, admin, desk
):
    ok(patch(client, admin, desk.id, active=False))
    fail_logins(client, clock, desk, 6)
    assert attempt_login(client, clock, desk).status_code == 401

    row = user_row(db, desk.id)
    assert (row.failed_logins, row.locked_until, row.last_login_at) == (0, None, None)
    attempts = [e for e in audit_rows(db, "staff.login") if e.entity_id == str(desk.id)]
    assert len(attempts) == 7
    assert {(e.after["result"], e.after["reason"]) for e in attempts} == {("failed", "inactive")}
    assert audit_rows(db, "staff.account_locked") == []


def test_a_session_of_an_inactive_account_is_refused_even_if_it_was_not_deleted(
    client, db, clock, desk
):
    headers = bearer(login(client, clock, desk))
    with db.begin() as conn:
        conn.execute(text("UPDATE users SET active = false WHERE id = :i"), {"i": desk.id})
    assert client.get("/staff/auth/session", headers=headers).status_code == 401


def test_reactivating_lets_the_user_sign_in_again_but_revives_no_session(
    client, db, clock, admin, desk
):
    old = bearer(login(client, clock, desk))
    before = stored(db, desk.id)
    ok(patch(client, admin, desk.id, active=False))

    assert ok(patch(client, admin, desk.id, active=True))["active"] is True

    assert differences(before, stored(db, desk.id)) == set()
    assert client.get("/staff/auth/session", headers=old).status_code == 401
    clock.advance(minutes=1)
    assert (
        client.get("/staff/auth/session", headers=bearer(login(client, clock, desk))).status_code
        == 200
    )
    assert [(e.before, e.after) for e in updates(db)] == [
        ({"active": True}, {"active": False}),
        ({"active": False}, {"active": True}),
    ]


def test_unlocking_an_inactive_account_does_not_turn_it_on(client, db, clock, admin, desk):
    ok(patch(client, admin, desk.id, active=False))
    ok(call(client, admin, "POST", f"/staff/users/{desk.id}/unlock"))
    assert listed(client, admin, desk.id)["active"] is False
    assert attempt_login(client, clock, desk).status_code == 401


# ---- the role, and the branch that follows from it ----


def test_a_staff_account_becomes_an_admin_and_belongs_to_no_branch(client, db, clock, admin, desk):
    headers = bearer(login(client, clock, desk))
    assert client.get("/admin/users", headers=headers).status_code == 403

    body = ok(patch(client, admin, desk.id, role="admin"))

    assert (body["role"], body["branch_id"]) == ("admin", None)
    # The role is read on every request, so it applies to the session already open.
    assert client.get("/admin/users", headers=headers).status_code == 200
    (entry,) = updates(db)
    assert entry.before == {"role": "staff", "branch_id": desk.branch_id}
    assert entry.after == {"role": "admin", "branch_id": None}


def test_an_admin_becomes_staff_of_the_branch_given(client, db, clock, admin, second_admin, branch):
    headers = bearer(login(client, clock, second_admin))

    body = ok(patch(client, admin, second_admin.id, role="staff", branch_id=branch))

    assert (body["role"], body["branch_id"]) == ("staff", branch)
    assert client.get("/admin/users", headers=headers).status_code == 403
    (entry,) = updates(db)
    assert entry.before == {"role": "admin", "branch_id": None}
    assert entry.after == {"role": "staff", "branch_id": branch}


def test_an_admin_cannot_become_staff_without_a_known_branch(client, db, admin, second_admin):
    before = stored(db, second_admin.id)
    refused(patch(client, admin, second_admin.id, role="staff"), 422, "branch_required")
    unknown = patch(client, admin, second_admin.id, role="staff", branch_id=UNKNOWN)
    refused(unknown, 404, "not_found")
    assert differences(before, stored(db, second_admin.id)) == set()
    assert updates(db) == []


def test_a_branch_without_a_change_of_role_is_refused(client, db, admin, desk, branch):
    before = stored(db, desk.id)
    refused(
        patch(client, admin, desk.id, role="staff", branch_id=branch), 422, "branch_not_allowed"
    )
    refused(
        patch(client, admin, desk.id, role="staff", branch_id=branch, active=False),
        422,
        "branch_not_allowed",
    )
    assert differences(before, stored(db, desk.id)) == set()
    assert updates(db) == []


def test_role_and_active_state_change_together_in_one_audit_entry(
    client, db, admin, second_admin, branch
):
    body = ok(patch(client, admin, second_admin.id, role="staff", branch_id=branch, active=False))
    assert (body["role"], body["branch_id"], body["active"]) == ("staff", branch, False)
    (entry,) = updates(db)
    assert entry.before == {"role": "admin", "branch_id": None, "active": True}
    assert entry.after == {"role": "staff", "branch_id": branch, "active": False}


# ---- your own account, and the last active admin ----


@pytest.mark.parametrize("change", [{"active": False}, {"role": "staff"}])
def test_an_admin_cannot_change_their_own_role_or_active_state(
    client, db, admin, second_admin, branch, change
):
    if "role" in change:
        change = {**change, "branch_id": branch}
    before = stored(db, admin.user.id)
    refused(patch(client, admin, admin.user.id, **change), 409, "cannot_change_self")
    assert differences(before, stored(db, admin.user.id)) == set()
    assert sessions(db, admin.user.id) == 1
    assert updates(db) == []


def wait_for_a_blocked_query(db) -> None:
    """Until another connection waits for a row lock. Polls the real server; no clock is used."""
    for _ in range(500):
        with db.connect() as conn:
            waiting = conn.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            ).scalar_one()
        if waiting:
            return
        time.sleep(0.01)
    raise AssertionError("no request waited for the lock")


@pytest.mark.parametrize("change", [{"active": False}, {"role": "staff"}])
def test_the_last_active_admin_is_not_removed_when_two_admins_remove_each_other(
    client, db, admin, second_admin, branch, change
):
    """The caller is an active admin and never the target, so the last one can only be reached
    while the caller is being turned off by someone else. The request waits for that change."""
    if "role" in change:
        change = {**change, "branch_id": branch}
    with ThreadPoolExecutor(1) as pool:
        with db.begin() as other:
            other.execute(
                text("UPDATE users SET active = false WHERE id = :i"), {"i": admin.user.id}
            )
            waiting = pool.submit(patch, client, admin, second_admin.id, **change)
            wait_for_a_blocked_query(db)
        refused(waiting.result(timeout=30), 409, "last_active_admin")
    row = stored(db, second_admin.id)
    assert (row["role"], row["active"]) == ("admin", True)
    assert updates(db) == []


def test_an_admin_in_a_temporary_lock_still_counts_as_an_active_admin(
    client, db, clock, admin, second_admin, settings
):
    third = make_staff(db, settings, role="admin")
    fail_logins(client, clock, third, 5)
    assert listed(client, admin, third.id)["locked"] is True
    assert ok(patch(client, admin, second_admin.id, active=False))["active"] is False


def patch_while_the_caller_is_removed(client, db, admin, removal, target_id):
    """The caller's request passes the session check, then waits while ``removal`` is saved."""
    with ThreadPoolExecutor(1) as pool:
        with db.begin() as other:
            other.execute(text(f"UPDATE users SET {removal} WHERE id = :i"), {"i": admin.user.id})
            waiting = pool.submit(patch, client, admin, target_id, active=False)
            wait_for_a_blocked_query(db)
        return waiting.result(timeout=30)


@pytest.mark.parametrize("target_role", ["admin", "staff"])
@pytest.mark.parametrize(
    "removal",
    ["active = false", "role = 'staff', branch_id = (SELECT min(id) FROM branches)"],
    ids=["turned off", "made staff"],
)
def test_a_caller_removed_while_their_request_waits_changes_nothing(
    client, db, clock, settings, admin, second_admin, desk, removal, target_role
):
    make_staff(db, settings, role="admin")  # so the target is not the last active admin
    target = {"admin": second_admin, "staff": desk}[target_role]
    guard = client.get("/admin/users", headers=bearer(login(client, clock, desk)))
    if target_role == "admin":
        login(client, clock, target)
    before = stored(db, target.id)

    response = patch_while_the_caller_is_removed(client, db, admin, removal, target.id)

    refused(response, 403, "forbidden")
    assert response.json() == guard.json()  # the answer any other role gets
    assert differences(before, stored(db, target.id)) == set()
    assert sessions(db, target.id) == 1
    assert updates(db) == []


def test_a_removed_caller_is_refused_as_such_when_the_only_other_admin_is_in_a_temporary_lock(
    client, db, clock, settings, admin, second_admin
):
    """Not ``last_active_admin``: the third admin counts as active, since the lock runs out."""
    third = make_staff(db, settings, role="admin")
    fail_logins(client, clock, third, 5)
    response = patch_while_the_caller_is_removed(
        client, db, admin, "active = false", second_admin.id
    )
    refused(response, 403, "forbidden")
    assert stored(db, second_admin.id)["active"] is True
    assert updates(db) == []


def test_an_inactive_admin_can_become_staff(client, db, admin, second_admin, branch):
    ok(patch(client, admin, second_admin.id, active=False))
    body = ok(patch(client, admin, second_admin.id, role="staff", branch_id=branch))
    assert (body["role"], body["active"]) == ("staff", False)


# ---- the no-op, the answer and the audit entry ----


def test_a_change_to_what_is_already_there_is_accepted_without_an_audit_entry(
    client, db, clock, admin, desk
):
    login(client, clock, desk)
    row = listed(client, admin, desk.id)
    before = stored(db, desk.id)
    for body in (
        {"active": True},
        {"role": "staff"},
        {"role": "staff", "active": True},
        {"role": "staff", "branch_id": desk.branch_id},  # the same request sent twice
    ):
        assert ok(patch(client, admin, desk.id, **body)) == row
    own = listed(client, admin, admin.user.id)
    assert ok(patch(client, admin, admin.user.id, role="admin", active=True)) == own
    assert differences(before, stored(db, desk.id)) == set()
    assert sessions(db, desk.id) == 1
    assert updates(db) == []


def test_the_other_fields_do_not_change(client, db, clock, admin, desk):
    login(client, clock, desk)
    fail_logins(client, clock, desk, 2)
    before = stored(db, desk.id)

    ok(patch(client, admin, desk.id, active=False))
    assert differences(before, stored(db, desk.id)) == {"active"}

    ok(patch(client, admin, desk.id, role="admin"))
    assert differences(before, stored(db, desk.id)) == {"active", "role", "branch_id"}


def test_the_answer_is_the_row_the_list_gives(client, admin, desk):
    assert listed(client, admin, desk.id)["active"] is True
    changed = ok(patch(client, admin, desk.id, active=False))
    assert changed == listed(client, admin, desk.id)
    assert changed["active"] is False


def test_the_change_is_audited_with_before_and_after_and_no_secret(client, db, clock, admin, desk):
    ok(patch(client, admin, desk.id, active=False))

    (entry,) = updates(db)
    assert entry.actor == f"user:{admin.user.id}"
    assert (entry.entity, entry.entity_id) == ("user", str(desk.id))
    assert entry.at == clock.now()
    # Exactly these keys, so no name, address or credential can be in the entry.
    assert entry.before == {"active": True}
    assert entry.after == {"active": False}
    page = ok(call(client, admin, "GET", "/admin/audit?action=admin.user.update"))
    (shown,) = page["entries"]
    assert (shown["before"], shown["after"]) == (entry.before, entry.after)


# ---- an inactive admin is no help when another admin is locked out ----


def test_break_glass_ignores_an_inactive_admin_as_the_one_who_could_unlock(
    client, db, settings, clock, admin, second_admin
):
    ok(patch(client, admin, second_admin.id, active=False))
    officer = make_staff(db, settings, role="privacy_officer")
    headers = bearer(login(client, clock, officer))
    fail_logins(client, clock, admin.user, 5)
    response = client.post(
        f"/staff/users/{admin.user.id}/break-glass-unlock",
        json={"reason": "Ticket 123: the only active admin is locked out"},
        headers=headers,
    )
    assert response.status_code == 200
    assert user_row(db, admin.user.id).locked_until is None


def test_an_inactive_admin_is_not_emailed_about_a_lockout(client, clock, admin, second_admin, desk):
    ok(patch(client, admin, second_admin.id, active=False))
    fail_logins(client, clock, desk, 5)
    told_only_the_active_admin = [m.to for m in client.app.state.email.sent] == [admin.user.email]
    assert told_only_the_active_admin
