"""Read-only dashboard counts for admin and staff (issue #224; STF-05, STF-08, STF-09, STF-22,
REP-04, REP-05).

Counts only. The exact key set is checked, so a field that could identify a patient cannot be
added without changing a test. The clock starts at 2026-03-02 09:00 in India, a Monday.
"""

from datetime import UTC, datetime, time, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text

from tests.auth_helpers import bearer as patient_bearer
from tests.auth_helpers import login as patient_login
from tests.auth_helpers import phone
from tests.factories import (
    make_account,
    make_appointment,
    make_branch,
    make_doctor,
    make_pending_booking,
    make_profile,
    make_service,
    make_shift,
    make_specialty,
)
from tests.staff_helpers import bearer, login, make_staff

IST = ZoneInfo("Asia/Kolkata")
COUNT_KEYS = {
    "appointments",
    "upcoming",
    "awaiting_patient_confirmation",
    "completed",
    "cancelled",
    "no_show",
    "doctors",
    "staff_accounts",
    "patients",
}
BRANCH_KEYS = {"branch_id", "name", "date", "counts"}
PATHS = ["/admin/dashboard", "/staff/dashboard"]


@pytest.fixture
def world(db):
    """Two branches, each with one night doctor (22:00 to 06:00), and one patient account."""
    with db.begin() as conn:
        spec = make_specialty(conn)
        service = make_service(conn, spec)
        shift = make_shift(conn, "Night", time(22, 0), time(6, 0))
        common = {"specialty_id": spec, "shift_id": shift, "service_ids": [service]}
        a = make_branch(conn, "Branch A")
        b = make_branch(conn, "Branch B")
        doc_a = make_doctor(conn, branch_id=a, **common)
        doc_b = make_doctor(conn, branch_id=b, name="Dr. Other", **common)
        account, profile = make_account(conn)
    return SimpleNamespace(
        a=a,
        b=b,
        doctors={a: doc_a, b: doc_b},
        common=common,
        service=service,
        account=account,
        profile=profile,
    )


@pytest.fixture
def admin_user(db, settings):
    return make_staff(db, settings, role="admin")


@pytest.fixture
def staff_user(db, settings, world):
    return make_staff(db, settings, branch_id=world.a)


def ist(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 3, day, hour, minute, tzinfo=IST)


def visit(conn, world, branch, start_at, status="confirmed", **who):
    who = who or {"account_id": world.account, "profile_id": world.profile}
    return make_appointment(
        conn,
        start_at=start_at,
        status=status,
        branch_id=branch,
        doctor_id=world.doctors[branch],
        service_id=world.service,
        **who,
    )


def read(client, clock, user, path) -> dict:
    response = client.get(path, headers=bearer(login(client, clock, user)))
    assert response.status_code == 200, response.text
    return response.json()


def admin_dashboard(client, clock, user) -> tuple[dict, dict[int, dict]]:
    """The overall counts, and each branch by id."""
    body = read(client, clock, user, "/admin/dashboard")
    return body["overall"], {line["branch_id"]: line for line in body["branches"]}


# STF-09, REP-05: the exact keys, and nothing below them but numbers.
def test_the_response_keys_are_an_exact_fixed_set(client, db, clock, world, admin_user, staff_user):
    with db.begin() as conn:
        visit(conn, world, world.a, ist(2, 23))
    body = read(client, clock, admin_user, "/admin/dashboard")
    assert set(body) == {"overall", "branches"}
    assert set(body["overall"]) == COUNT_KEYS
    own = read(client, clock, staff_user, "/staff/dashboard")
    for line in [*body["branches"], own]:
        assert set(line) == BRANCH_KEYS
        assert set(line["counts"]) == COUNT_KEYS
        assert line["date"] == "2026-03-02"
    for counts in [body["overall"], own["counts"], *(x["counts"] for x in body["branches"])]:
        assert all(type(value) is int for value in counts.values())


# STF-05, STF-08: the wrong role is refused, and so is everyone without a portal session.
@pytest.mark.parametrize(
    ("path", "role"),
    [
        ("/admin/dashboard", "staff"),
        ("/admin/dashboard", "privacy_officer"),
        ("/staff/dashboard", "admin"),
        ("/staff/dashboard", "privacy_officer"),
    ],
)
def test_the_wrong_role_is_refused(client, db, settings, clock, path, role):
    headers = bearer(login(client, clock, make_staff(db, settings, role=role)))
    assert client.get(path, headers=headers).status_code == 403


@pytest.mark.parametrize("path", PATHS)
def test_no_portal_session_is_unauthorised(client, sms, path):
    assert client.get(path).status_code == 401
    patient = patient_bearer(patient_login(client, sms, phone(224)))
    assert client.get(path, headers=patient).status_code == 401


# STF-22: one branch per account; the request cannot name another.
def test_staff_see_only_their_own_branch(client, db, clock, world, staff_user):
    with db.begin() as conn:
        visit(conn, world, world.a, ist(2, 23))
        for hour in (1, 2, 3):
            visit(conn, world, world.b, ist(2, hour), "no_show")
    headers = bearer(login(client, clock, staff_user))
    own = client.get("/staff/dashboard", headers=headers).json()
    assert (own["branch_id"], own["name"]) == (world.a, "Branch A")
    assert (own["counts"]["appointments"], own["counts"]["no_show"]) == (1, 0)
    asked = client.get("/staff/dashboard", params={"branch_id": world.b}, headers=headers)
    assert asked.json() == own
    operation = client.app.openapi()["paths"]["/staff/dashboard"]["get"]
    assert "branch_id" not in [p["name"] for p in operation.get("parameters", [])]


def test_staff_and_admin_read_the_same_counts_for_a_branch(
    client, db, clock, world, admin_user, staff_user
):
    with db.begin() as conn:
        visit(conn, world, world.a, ist(2, 1), "completed")
        visit(conn, world, world.a, ist(2, 23))
    _, branches = admin_dashboard(client, clock, admin_user)
    assert read(client, clock, staff_user, "/staff/dashboard") == branches[world.a]


def test_each_status_is_counted_per_branch_and_overall(client, db, clock, world, admin_user):
    with db.begin() as conn:
        visit(conn, world, world.a, ist(2, 1), "completed")
        visit(conn, world, world.a, ist(2, 2), "completed")
        visit(conn, world, world.a, ist(2, 3), "cancelled")
        visit(conn, world, world.a, ist(2, 23))
        visit(conn, world, world.b, ist(2, 4), "no_show")
    overall, branches = admin_dashboard(client, clock, admin_user)

    def figures(counts):
        return [counts[k] for k in ("appointments", "completed", "cancelled", "no_show")]

    assert figures(branches[world.a]["counts"]) == [4, 2, 1, 0]
    assert figures(branches[world.b]["counts"]) == [1, 0, 0, 1]
    assert figures(overall) == [5, 2, 1, 1]


# REP-04: one night shift is split at the branch's midnight, as in the reports.
def test_the_night_shift_is_split_at_the_branch_midnight(client, db, clock, world, admin_user):
    with db.begin() as conn:
        visit(conn, world, world.a, ist(2, 0), "completed")  # first instant of Monday
        visit(conn, world, world.a, ist(2, 23, 30), "completed")
        visit(conn, world, world.a, ist(3, 0), "completed")  # first instant of Tuesday
        visit(conn, world, world.a, ist(3, 2), "completed")
        visit(conn, world, world.a, ist(3, 5), "completed")
    clock.advance(hours=14, minutes=59)  # Monday 23:59
    _, branches = admin_dashboard(client, clock, admin_user)
    assert branches[world.a]["date"] == "2026-03-02"
    assert branches[world.a]["counts"]["completed"] == 2
    clock.advance(minutes=1)  # Tuesday 00:00, still Monday in UTC
    _, branches = admin_dashboard(client, clock, admin_user)
    assert branches[world.a]["date"] == "2026-03-03"
    assert branches[world.a]["counts"]["completed"] == 3


def test_each_branch_follows_its_own_local_day(client, db, clock, world, admin_user):
    with db.begin() as conn:
        far = make_branch(conn, "Branch Far", "America/New_York")
        world.doctors[far] = make_doctor(conn, branch_id=far, name="Dr. Far", **world.common)
        # 04:00 UTC is Monday morning in India and still Sunday evening in New York.
        for branch in (world.a, far):
            visit(conn, world, branch, datetime(2026, 3, 2, 4, 0, tzinfo=UTC), "completed")
            visit(conn, world, branch, datetime(2026, 3, 2, 18, 0, tzinfo=UTC), "completed")
    overall, branches = admin_dashboard(client, clock, admin_user)
    assert (branches[world.a]["date"], branches[far]["date"]) == ("2026-03-02", "2026-03-01")
    assert branches[world.a]["counts"]["completed"] == 2
    assert branches[far]["counts"]["completed"] == 1
    assert overall["completed"] == 3


@pytest.mark.parametrize("advance", [0, 14 * 60 + 59, 15 * 60])  # 09:00, 23:59 and midnight
def test_the_dashboard_matches_the_reports(client, db, clock, world, admin_user, advance):
    with db.begin() as conn:
        statuses = ("confirmed", "completed", "cancelled", "no_show")
        for n in range(36):  # every two hours across three local days
            start = ist(1, 0) + timedelta(hours=2 * n)
            visit(conn, world, (world.a, world.b)[n % 3 == 0], start, statuses[n % 4])
    clock.advance(minutes=advance)
    headers = bearer(login(client, clock, admin_user))
    body = client.get("/admin/dashboard", headers=headers).json()
    day = body["branches"][0]["date"]
    following = (datetime.fromisoformat(day) + timedelta(days=1)).date().isoformat()
    report = client.get(
        "/admin/reports", params={"start": day, "end": following}, headers=headers
    ).json()

    def same(counts, bookings):
        assert counts["appointments"] == bookings["total"] > 0
        for status in ("completed", "cancelled", "no_show"):
            assert counts[status] == bookings[status]

    same(body["overall"], report["overall"]["bookings"])
    for line, reported in zip(body["branches"], report["branches"], strict=True):
        assert line["branch_id"] == reported["branch_id"]
        same(line["counts"], reported["bookings"])


def test_upcoming_is_confirmed_and_not_started_on_any_later_day(
    client, db, clock, world, admin_user
):
    with db.begin() as conn:
        visit(conn, world, world.a, ist(2, 9))  # starts exactly now
        visit(conn, world, world.a, ist(2, 9, 30))
        visit(conn, world, world.a, ist(20, 23))
        visit(conn, world, world.a, ist(21, 23), "cancelled")
        visit(conn, world, world.b, ist(3, 1))
    overall, branches = admin_dashboard(client, clock, admin_user)
    assert branches[world.a]["counts"]["upcoming"] == 2
    assert branches[world.b]["counts"]["upcoming"] == 1
    assert overall["upcoming"] == 3


def test_awaiting_confirmation_counts_live_holds_and_change_requests(
    client, db, clock, world, admin_user
):
    soon = clock.now() + timedelta(minutes=5)
    with db.begin() as conn:

        def hold(n, branch, hour, expires_at=soon):
            account, profile = make_account(conn, phone(100 + n))
            make_pending_booking(
                conn,
                account_id=account,
                profile_id=profile,
                doctor_id=world.doctors[branch],
                service_id=world.service,
                start_at=ist(3, hour),
                end_at=ist(3, hour, 30),
                expires_at=expires_at,
            )
            return account

        hold(1, world.a, 1)
        hold(2, world.b, 1)
        hold(3, world.a, 2, expires_at=clock.now())  # run out, not yet swept
        finished = hold(4, world.a, 3)
        conn.execute(
            text("UPDATE pending_actions SET status = 'confirmed' WHERE account_id = :a"),
            {"a": finished},
        )
        conn.execute(
            text(
                "INSERT INTO pending_actions (account_id, profile_id, type, appointment_id, "
                "doctor_id, service_id, expires_at) VALUES (:a, :p, 'cancel', :ap, :d, :s, :e)"
            ),
            {
                "a": world.account,
                "p": world.profile,
                "ap": visit(conn, world, world.a, ist(4, 1)),
                "d": world.doctors[world.a],
                "s": world.service,
                "e": soon,
            },
        )
    overall, branches = admin_dashboard(client, clock, admin_user)
    assert branches[world.a]["counts"]["awaiting_patient_confirmation"] == 2
    assert branches[world.b]["counts"]["awaiting_patient_confirmation"] == 1
    assert overall["awaiting_patient_confirmation"] == 3
    clock.advance(minutes=5)
    overall, _ = admin_dashboard(client, clock, admin_user)
    assert overall["awaiting_patient_confirmation"] == 0


def test_doctors_and_staff_accounts_are_the_active_ones(
    client, db, settings, clock, world, admin_user, staff_user
):
    off = make_staff(db, settings, branch_id=world.a)
    make_staff(db, settings, branch_id=world.b)
    others = [make_staff(db, settings, role=role) for role in ("admin", "privacy_officer")]
    with db.begin() as conn:
        for other in others:  # tied to the branch, but not staff accounts
            conn.execute(
                text("UPDATE users SET branch_id = :b WHERE id = :u"),
                {"b": world.a, "u": other.id},
            )
        gone = make_doctor(conn, branch_id=world.a, name="Dr. Gone", **world.common)
        conn.execute(text("UPDATE doctors SET active = false WHERE id = :d"), {"d": gone})
        conn.execute(text("UPDATE users SET active = false WHERE id = :u"), {"u": off.id})
    overall, branches = admin_dashboard(client, clock, admin_user)
    for branch in (world.a, world.b):
        counts = branches[branch]["counts"]
        assert (counts["doctors"], counts["staff_accounts"]) == (1, 1)
    assert (overall["doctors"], overall["staff_accounts"]) == (2, 2)


def test_a_patient_seen_at_both_branches_is_counted_once_overall(
    client, db, clock, world, admin_user
):
    with db.begin() as conn:
        for branch in (world.a, world.b):
            visit(conn, world, branch, ist(1, 1), "completed")
            visit(conn, world, branch, ist(1, 2), "cancelled")
        child = make_profile(conn, world.account)
        visit(conn, world, world.a, ist(1, 3), account_id=world.account, profile_id=child)
        both, both_profile = make_account(conn, phone(103))  # a second patient at both branches
        for branch in (world.a, world.b):
            visit(conn, world, branch, ist(1, 5), account_id=both, profile_id=both_profile)
        make_account(conn, phone(101))  # registered, never booked
        left, left_profile = make_account(conn, phone(102))
        visit(conn, world, world.a, ist(1, 4), account_id=left, profile_id=left_profile)
        conn.execute(
            text("UPDATE patient_accounts SET deleted_at = now() WHERE id = :a"), {"a": left}
        )
    overall, branches = admin_dashboard(client, clock, admin_user)
    assert branches[world.a]["counts"]["patients"] == 3
    assert branches[world.b]["counts"]["patients"] == 2
    assert overall["patients"] == 4  # not 5, the sum of the branches


def test_a_clinic_with_no_branches_reads_as_zero(client, clock, admin_user):
    body = read(client, clock, admin_user, "/admin/dashboard")
    assert body == {"overall": dict.fromkeys(COUNT_KEYS, 0), "branches": []}
