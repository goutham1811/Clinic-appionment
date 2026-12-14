"""Accounts, dependents and walk-in profiles (plan sections 6, 9.7 and 12; D3, D10, D15, D23,
D30). Tests ACC-01 to ACC-12. Phones, names and codes are obvious fakes."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.auth.sessions import create_session
from app.jobs.retention import run_retention
from tests.auth_helpers import PHONE_A, PHONE_B, phone, read_code
from tests.auth_helpers import bearer as patient_bearer
from tests.auth_helpers import login as patient_login
from tests.factories import make_account, make_appointment, make_profile
from tests.staff_helpers import audit_rows, make_staff
from tests.staff_helpers import bearer as staff_bearer
from tests.staff_helpers import login as staff_login

NEW_PHONE = phone(777)
WALK_IN_PHONE = phone(555)


@pytest.fixture
def desk(client, clock, db, settings):
    """Auth headers for a front-desk member at their own branch."""
    user = make_staff(db, settings, role="staff")
    return staff_bearer(staff_login(client, clock, user))


def count(db, sql: str, **params) -> int:
    with db.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


def profile_body(**overrides) -> dict:
    body = {
        "name": "Test Child",
        "relationship": "child",
        "date_of_birth": "2018-05-01",
        "guardian_consent": True,
    }
    return {**body, **overrides}


def account_with_profiles(db, account_phone: str, *, children: int = 1):
    """A verified account with a self profile and some children. Returns the ids."""
    with db.begin() as conn:
        account_id, self_id = make_account(conn, account_phone)
        kids = [
            make_profile(
                conn,
                account_id,
                name=f"Test Child {n}",
                minor=True,
                consent_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
            for n in range(children)
        ]
    return account_id, self_id, kids


def request_read_back(client, desk, sms, walk_in_phone: str = WALK_IN_PHONE) -> str:
    response = client.post("/staff/walk-ins/read-back", json={"phone": walk_in_phone}, headers=desk)
    assert response.status_code == 202, response.text
    return read_code(sms, walk_in_phone)


def create_walk_in(client, desk, **fields):
    body = {"name": "Walk In Person", "date_of_birth": "1990-01-01", **fields}
    return client.post("/staff/walk-ins", json=body, headers=desk)


# ---- patient side: profiles (ACC-01 to ACC-06) ----


def test_acc_01_an_account_lists_its_own_profiles(client, sms, db):
    account_with_profiles(db, PHONE_A)
    account_with_profiles(db, PHONE_B)
    session = patient_login(client, sms, PHONE_A)

    response = client.get("/profiles", headers=patient_bearer(session))

    assert response.status_code == 200
    profiles = response.json()["profiles"]
    assert [p["relationship"] for p in profiles] == ["self", "child"]
    assert [p["label"] for p in profiles] == ["Profile 1 (self)", "Profile 2 (child)"]
    assert profiles[1]["is_minor"] is True
    assert "Test Patient" not in response.text and "Test Child" not in response.text  # no names


def test_listing_profiles_needs_a_verified_session(client):
    assert client.get("/profiles").status_code == 401


def test_acc_02_another_account_cannot_read_a_profile_or_appointment(client, sms, seeded_db):
    account_a, self_a, [child_a] = account_with_profiles(seeded_db, PHONE_A)
    with seeded_db.begin() as conn:
        appointment_a = make_appointment(
            conn,
            account_id=account_a,
            profile_id=child_a,
            start_at=datetime(2026, 3, 3, 4, 0, tzinfo=UTC),
        )
    account_with_profiles(seeded_db, PHONE_B)
    b = patient_bearer(patient_login(client, sms, PHONE_B))
    a = patient_bearer(patient_login(client, sms, PHONE_A))

    missing_profile = client.get("/profiles/999999", headers=b)
    refused_profile = client.get(f"/profiles/{child_a}", headers=b)
    missing_appointment = client.get("/appointments/999999", headers=b)
    refused_appointment = client.get(f"/appointments/{appointment_a}", headers=b)

    assert refused_profile.status_code == missing_profile.status_code == 404
    assert refused_profile.json() == missing_profile.json()  # nothing tells the two apart
    assert refused_appointment.status_code == missing_appointment.status_code == 404
    assert refused_appointment.json() == missing_appointment.json()
    # The owner can read both. The appointment shows doctor, date and time, never a name.
    assert client.get(f"/profiles/{child_a}", headers=a).json()["label"] == "Profile 2 (child)"
    own = client.get(f"/appointments/{appointment_a}", headers=a)
    assert own.status_code == 200
    assert own.json()["start_at"].startswith("2026-03-03T04:00:00")
    assert "Test Child" not in own.text


def test_acc_03_a_guardian_adds_a_minor_with_recorded_consent(client, sms, clock, db):
    account_with_profiles(db, PHONE_A, children=0)
    headers = patient_bearer(patient_login(client, sms, PHONE_A))

    response = client.post("/profiles", json=profile_body(), headers=headers)

    assert response.status_code == 201, response.text
    created = response.json()
    assert created["is_minor"] is True and created["relationship"] == "child"
    with db.connect() as conn:
        row = conn.execute(
            text("SELECT is_minor, guardian_consent_at FROM patient_profiles WHERE id = :i"),
            {"i": created["id"]},
        ).one()
    assert row.is_minor is True
    assert row.guardian_consent_at == clock.now()


def test_an_adult_dependent_needs_no_consent(client, sms, clock, db):
    account_with_profiles(db, PHONE_A, children=0)
    headers = patient_bearer(patient_login(client, sms, PHONE_A))

    response = client.post(
        "/profiles",
        json=profile_body(
            relationship="spouse", date_of_birth="1988-02-03", guardian_consent=False
        ),
        headers=headers,
    )

    assert response.status_code == 201
    assert response.json()["is_minor"] is False
    assert response.json()["guardian_consent_at"] is None


def test_acc_04_a_minor_without_the_consent_tick_is_refused(client, sms, db):
    account_with_profiles(db, PHONE_A, children=0)
    headers = patient_bearer(patient_login(client, sms, PHONE_A))

    response = client.post("/profiles", json=profile_body(guardian_consent=False), headers=headers)

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "guardian_consent_required"
    assert count(db, "SELECT count(*) FROM patient_profiles WHERE is_minor") == 0
    # Leaving the tick out entirely is the same refusal.
    body = profile_body()
    del body["guardian_consent"]
    assert client.post("/profiles", json=body, headers=headers).status_code == 422


def test_a_minor_cannot_be_the_accounts_own_profile(client, sms, db):
    account_with_profiles(db, PHONE_A, children=0)
    headers = patient_bearer(patient_login(client, sms, PHONE_A))
    body = profile_body(relationship="self")

    response = client.post("/profiles", json=body, headers=headers)

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "minor_must_be_dependent"


def test_acc_05_an_anonymous_session_cannot_create_a_minor(client, db):
    response = client.post("/profiles", json=profile_body())

    assert response.status_code == 401
    assert count(db, "SELECT count(*) FROM patient_profiles") == 0


def test_acc_05_an_unverified_account_cannot_create_a_minor(client, clock, db):
    with db.begin() as conn:
        account_id, _ = make_account(conn, WALK_IN_PHONE, verified=False)
        token, _, _ = create_session(conn, account_id, clock.now())

    response = client.post(
        "/profiles", json=profile_body(), headers={"Authorization": f"Bearer {token}"}
    )

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "account_not_verified"
    assert count(db, "SELECT count(*) FROM patient_profiles WHERE is_minor") == 0


def test_the_client_cannot_set_the_minor_flag_or_consent_time(client, sms, db):
    account_with_profiles(db, PHONE_A, children=0)
    headers = patient_bearer(patient_login(client, sms, PHONE_A))

    for extra in ({"is_minor": False}, {"guardian_consent_at": "2020-01-01T00:00:00Z"}):
        response = client.post("/profiles", json={**profile_body(), **extra}, headers=headers)
        assert response.status_code == 422


def test_a_new_patient_can_add_their_own_profile_once(client, sms, db):
    headers = patient_bearer(patient_login(client, sms, PHONE_A))  # OTP creates the account
    own = {"name": "Test Adult", "relationship": "self", "date_of_birth": "1990-04-05"}

    first = client.post("/profiles", json=own, headers=headers)
    second = client.post("/profiles", json=own, headers=headers)

    assert first.status_code == 201 and first.json()["label"] == "Profile 1 (self)"
    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "self_profile_exists"


def test_acc_06_a_phone_number_belongs_to_one_account(client, sms, db):
    with db.begin() as conn:
        make_account(conn, PHONE_A)
    with pytest.raises(IntegrityError), db.begin() as conn:
        conn.execute(
            text("INSERT INTO users (role, phone) VALUES ('patient', :p)"),
            {"p": PHONE_A},
        )
        user_id = conn.execute(text("SELECT max(id) FROM users")).scalar_one()
        conn.execute(
            text("INSERT INTO patient_accounts (user_id, phone) VALUES (:u, :p)"),
            {"u": user_id, "p": PHONE_A},
        )
    # Logging in again with the same number reuses the account instead of creating a second.
    patient_login(client, sms, PHONE_A)
    assert count(db, "SELECT count(*) FROM patient_accounts WHERE phone = :p", p=PHONE_A) == 1


def test_acc_06_staff_cannot_create_a_walk_in_on_a_number_that_has_an_account(
    client, sms, db, desk
):
    with db.begin() as conn:
        make_account(conn, WALK_IN_PHONE)

    response = client.post("/staff/walk-ins/read-back", json={"phone": WALK_IN_PHONE}, headers=desk)

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "phone_has_account"
    assert sms.last_to(WALK_IN_PHONE) is None  # nothing was sent to the existing patient


# ---- staff side: walk-ins (ACC-07 to ACC-10) ----


def test_acc_07_a_walk_in_with_a_read_back_code_gets_a_verified_phone(client, sms, db, desk):
    code = request_read_back(client, desk, sms)

    response = create_walk_in(client, desk, phone=WALK_IN_PHONE, read_back_code=code)

    assert response.status_code == 201, response.text
    created = response.json()
    assert created["staff_only"] is False and created["phone_verified"] is True
    with db.connect() as conn:
        account = conn.execute(
            text("SELECT phone, verified FROM patient_accounts WHERE id = :i"),
            {"i": created["account_id"]},
        ).one()
        profile = conn.execute(
            text("SELECT relationship, is_minor FROM patient_profiles WHERE id = :i"),
            {"i": created["profile_id"]},
        ).one()
    assert account.phone == WALK_IN_PHONE
    assert account.verified is False  # the person has not logged in yet
    assert (profile.relationship, profile.is_minor) == ("self", False)


def test_acc_07_creation_is_audited_without_the_phone(client, sms, db, desk):
    code = request_read_back(client, desk, sms)
    created = create_walk_in(client, desk, phone=WALK_IN_PHONE, read_back_code=code).json()

    (entry,) = audit_rows(db, "walk_in.created")

    assert entry.entity == "patient_account" and entry.entity_id == str(created["account_id"])
    assert entry.actor.startswith("user:")
    assert WALK_IN_PHONE not in json.dumps([entry.before, entry.after])
    assert "Walk In Person" not in json.dumps([entry.before, entry.after])


def test_acc_08_a_walk_in_with_no_phone_is_staff_only(client, db, desk):
    response = create_walk_in(client, desk)

    assert response.status_code == 201
    created = response.json()
    assert created["staff_only"] is True and created["phone_verified"] is False
    with db.connect() as conn:
        account = conn.execute(
            text("SELECT phone, verified FROM patient_accounts WHERE id = :i"),
            {"i": created["account_id"]},
        ).one()
        user_phone = conn.execute(
            text(
                "SELECT phone FROM users WHERE id = (SELECT user_id FROM patient_accounts "
                "WHERE id = :i)"
            ),
            {"i": created["account_id"]},
        ).scalar_one()
    assert account.phone is None and account.verified is False and user_phone is None


def test_acc_09_a_wrong_read_back_code_attaches_no_phone(client, sms, db, desk):
    code = request_read_back(client, desk, sms)
    wrong = "000000" if code != "000000" else "111111"

    response = create_walk_in(client, desk, phone=WALK_IN_PHONE, read_back_code=wrong)

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "read_back_code_invalid"
    assert count(db, "SELECT count(*) FROM patient_accounts") == 0
    assert count(db, "SELECT count(*) FROM patient_accounts WHERE phone = :p", p=WALK_IN_PHONE) == 0


def test_a_phone_without_any_code_is_refused(client, db, desk):
    response = create_walk_in(client, desk, phone=WALK_IN_PHONE)

    assert response.status_code == 422
    assert count(db, "SELECT count(*) FROM patient_accounts") == 0


def test_a_code_sent_without_a_phone_is_refused(client, db, desk):
    response = create_walk_in(client, desk, read_back_code="123456")

    assert response.status_code == 422
    assert count(db, "SELECT count(*) FROM patient_accounts") == 0


@pytest.mark.parametrize("code", ["12345", "1234567", "12345a", "", "   "])
def test_a_read_back_code_must_be_six_digits(client, sms, db, desk, code):
    request_read_back(client, desk, sms)

    response = create_walk_in(client, desk, phone=WALK_IN_PHONE, read_back_code=code)

    assert response.status_code == 422
    # Refused as malformed input, before the read-back is looked up, so no attempt is spent.
    assert isinstance(response.json()["detail"], list)
    assert count(db, "SELECT count(*) FROM phone_read_backs WHERE attempts > 0") == 0
    assert count(db, "SELECT count(*) FROM patient_accounts") == 0


def test_a_read_back_code_is_stripped_before_it_is_checked(client, sms, db, desk):
    code = request_read_back(client, desk, sms)

    response = create_walk_in(client, desk, phone=WALK_IN_PHONE, read_back_code=f" {code} ")

    assert response.status_code == 201
    assert response.json()["phone_verified"] is True


def test_a_code_works_once_and_only_for_the_staff_member_who_asked(
    client, clock, sms, db, settings, desk
):
    code = request_read_back(client, desk, sms)
    other_user = make_staff(db, settings, role="staff")
    other = staff_bearer(staff_login(client, clock, other_user))

    stolen = create_walk_in(client, other, phone=WALK_IN_PHONE, read_back_code=code)
    first = create_walk_in(client, desk, phone=WALK_IN_PHONE, read_back_code=code)
    reuse = create_walk_in(client, desk, phone=WALK_IN_PHONE, read_back_code=code)

    assert stolen.status_code == 422
    assert first.status_code == 201
    assert reuse.status_code in (409, 422)
    assert count(db, "SELECT count(*) FROM patient_accounts") == 1


def test_a_read_back_code_expires(client, clock, sms, db, desk):
    code = request_read_back(client, desk, sms)
    clock.advance(minutes=6)

    response = create_walk_in(client, desk, phone=WALK_IN_PHONE, read_back_code=code)

    assert response.status_code == 422
    assert count(db, "SELECT count(*) FROM patient_accounts") == 0


def test_a_read_back_code_locks_after_too_many_wrong_guesses(client, sms, db, desk, settings):
    code = request_read_back(client, desk, sms)
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(settings.otp_max_attempts):
        assert (
            create_walk_in(client, desk, phone=WALK_IN_PHONE, read_back_code=wrong).status_code
            == 422
        )

    response = create_walk_in(client, desk, phone=WALK_IN_PHONE, read_back_code=code)

    assert response.status_code == 422  # the right code no longer works
    assert count(db, "SELECT count(*) FROM patient_accounts") == 0


def test_read_back_codes_are_rate_limited_per_phone(client, sms, desk, settings):
    for _ in range(settings.otp_per_phone_per_hour):
        request_read_back(client, desk, sms)

    response = client.post("/staff/walk-ins/read-back", json={"phone": WALK_IN_PHONE}, headers=desk)

    assert response.status_code == 429
    assert len(sms.sent) == settings.otp_per_phone_per_hour


def test_a_minor_cannot_be_a_walk_in(client, db, desk):
    response = create_walk_in(client, desk, date_of_birth="2018-05-01")

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "minor_must_be_dependent"
    assert count(db, "SELECT count(*) FROM patient_accounts") == 0


def test_walk_in_routes_are_for_front_desk_only(client, clock, sms, db, settings):
    admin = staff_bearer(staff_login(client, clock, make_staff(db, settings, role="admin")))
    body = {"name": "Walk In Person", "date_of_birth": "1990-01-01"}
    patient = patient_bearer(patient_login(client, sms, PHONE_A))

    assert client.post("/staff/walk-ins", json=body).status_code == 401
    assert client.post("/staff/walk-ins", json=body, headers=patient).status_code == 401
    assert client.post("/staff/walk-ins", json=body, headers=admin).status_code == 403
    assert (
        client.post("/staff/walk-ins/read-back", json={"phone": NEW_PHONE}, headers=admin)
    ).status_code == 403


def test_acc_10_the_walk_in_logs_in_later_and_keeps_their_history(
    client, sms, seeded_db, desk, clock
):
    code = request_read_back(client, desk, sms)
    created = create_walk_in(client, desk, phone=WALK_IN_PHONE, read_back_code=code).json()
    with seeded_db.begin() as conn:
        appointment_id = make_appointment(
            conn,
            account_id=created["account_id"],
            profile_id=created["profile_id"],
            start_at=datetime(2026, 3, 3, 4, 0, tzinfo=UTC),
        )

    session = patient_login(client, sms, WALK_IN_PHONE)  # the first OTP login with that number
    headers = patient_bearer(session)

    assert (
        client.get("/auth/session", headers=headers).json()["account_id"] == created["account_id"]
    )
    profiles = client.get("/profiles", headers=headers).json()["profiles"]
    assert [p["id"] for p in profiles] == [created["profile_id"]]
    assert client.get(f"/appointments/{appointment_id}", headers=headers).status_code == 200
    assert count(seeded_db, "SELECT count(*) FROM patient_accounts") == 1
    assert count(seeded_db, "SELECT count(*) FROM patient_accounts WHERE verified") == 1
    (entry,) = audit_rows(seeded_db, "account.walk_in_claimed")
    assert entry.entity_id == str(created["account_id"]) and entry.actor == "system"


def test_a_staff_only_walk_in_can_not_log_in_by_phone_until_a_number_is_attached(
    client, sms, db, desk
):
    created = create_walk_in(client, desk).json()

    patient_login(client, sms, PHONE_A)  # an unrelated login makes its own account

    assert count(db, "SELECT count(*) FROM patient_accounts") == 2
    with db.connect() as conn:
        assert (
            conn.execute(
                text("SELECT phone FROM patient_accounts WHERE id = :i"),
                {"i": created["account_id"]},
            ).scalar_one()
            is None
        )


# ---- phone changes (ACC-11, ACC-12) ----


def test_acc_11_a_patient_cannot_change_their_own_phone(client, sms, db):
    with db.begin() as conn:
        make_account(conn, PHONE_A)
    headers = patient_bearer(patient_login(client, sms, PHONE_A))

    for method in ("put", "patch", "post"):
        response = getattr(client, method)(
            "/account/phone", json={"phone": NEW_PHONE}, headers=headers
        )
        assert response.status_code in (403, 405), (method, response.status_code)
    attempt = client.put("/account/phone", json={"phone": NEW_PHONE}, headers=headers)
    assert attempt.status_code == 403
    assert attempt.json()["detail"]["code"] == "phone_change_in_person"
    assert "front desk" in attempt.json()["detail"]["message"].lower()
    assert count(db, "SELECT count(*) FROM patient_accounts WHERE phone = :p", p=NEW_PHONE) == 0
    assert count(db, "SELECT count(*) FROM patient_accounts WHERE phone = :p", p=PHONE_A) == 1


def test_acc_12_front_desk_changes_a_phone_after_an_in_person_check(client, sms, db, desk):
    with db.begin() as conn:
        account_id, _ = make_account(conn, PHONE_A)
    old_session = patient_bearer(patient_login(client, sms, PHONE_A))

    response = client.post(
        f"/staff/accounts/{account_id}/phone",
        json={"phone": NEW_PHONE, "in_person_check": True},
        headers=desk,
    )

    assert response.status_code == 200, response.text
    with db.connect() as conn:
        assert (
            conn.execute(
                text("SELECT phone FROM patient_accounts WHERE id = :i"), {"i": account_id}
            ).scalar_one()
            == NEW_PHONE
        )
        assert (
            conn.execute(
                text(
                    "SELECT u.phone FROM users u JOIN patient_accounts a ON a.user_id = u.id "
                    "WHERE a.id = :i"
                ),
                {"i": account_id},
            ).scalar_one()
            == NEW_PHONE
        )
    (entry,) = audit_rows(db, "account.phone_changed")
    assert entry.entity == "patient_account" and entry.entity_id == str(account_id)
    assert entry.actor.startswith("user:")
    assert PHONE_A not in json.dumps([entry.before, entry.after])
    assert NEW_PHONE not in json.dumps([entry.before, entry.after])
    # The previous holder of the number is signed out, and the old number no longer logs in
    # to this account.
    assert client.get("/profiles", headers=old_session).status_code == 401
    assert patient_login(client, sms, NEW_PHONE)["session_token"]
    assert count(db, "SELECT count(*) FROM patient_accounts") == 1


def test_a_phone_change_needs_the_in_person_confirmation(client, db, desk):
    with db.begin() as conn:
        account_id, _ = make_account(conn, PHONE_A)

    for body in (
        {"phone": NEW_PHONE},
        {"phone": NEW_PHONE, "in_person_check": False},
    ):
        response = client.post(f"/staff/accounts/{account_id}/phone", json=body, headers=desk)
        assert response.status_code == 422
    assert count(db, "SELECT count(*) FROM patient_accounts WHERE phone = :p", p=PHONE_A) == 1
    assert audit_rows(db, "account.phone_changed") == []


def test_a_phone_cannot_move_onto_another_accounts_number(client, db, desk):
    with db.begin() as conn:
        account_id, _ = make_account(conn, PHONE_A)
        make_account(conn, PHONE_B)

    response = client.post(
        f"/staff/accounts/{account_id}/phone",
        json={"phone": PHONE_B, "in_person_check": True},
        headers=desk,
    )

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "phone_has_account"
    assert audit_rows(db, "account.phone_changed") == []


def test_phone_changes_are_for_front_desk_and_known_accounts_only(
    client, clock, sms, db, settings, desk
):
    with db.begin() as conn:
        account_id, _ = make_account(conn, PHONE_A)
    admin = staff_bearer(staff_login(client, clock, make_staff(db, settings, role="admin")))
    body = {"phone": NEW_PHONE, "in_person_check": True}
    patient = patient_bearer(patient_login(client, sms, PHONE_B))

    assert client.post(f"/staff/accounts/{account_id}/phone", json=body).status_code == 401
    assert (
        client.post(f"/staff/accounts/{account_id}/phone", json=body, headers=patient).status_code
        == 401
    )
    assert (
        client.post(f"/staff/accounts/{account_id}/phone", json=body, headers=admin).status_code
        == 403
    )
    assert client.post("/staff/accounts/999999/phone", json=body, headers=desk).status_code == 404


def test_a_staff_only_walk_in_gets_a_phone_through_the_in_person_change(client, db, desk):
    created = create_walk_in(client, desk).json()

    response = client.post(
        f"/staff/accounts/{created['account_id']}/phone",
        json={"phone": NEW_PHONE, "in_person_check": True},
        headers=desk,
    )

    assert response.status_code == 200
    assert count(db, "SELECT count(*) FROM patient_accounts WHERE phone = :p", p=NEW_PHONE) == 1
    # Still unverified until the person logs in with the number.
    assert count(db, "SELECT count(*) FROM patient_accounts WHERE verified") == 0


# ---- retention of the read-back log ----


def test_read_back_codes_are_purged_with_the_otp_logs(client, clock, sms, db, desk):
    request_read_back(client, desk, sms)
    clock.advance(days=31)

    run_retention(db, clock.now())

    assert count(db, "SELECT count(*) FROM phone_read_backs") == 0


def test_a_profile_added_at_seventeen_stops_being_a_minor_on_the_birthday(client, sms, clock, db):
    account_with_profiles(db, PHONE_A, children=0)
    headers = patient_bearer(patient_login(client, sms, PHONE_A))
    birth = clock.now().date().replace(year=clock.now().year - 18) + timedelta(days=30)
    created = client.post(
        "/profiles", json=profile_body(date_of_birth=birth.isoformat()), headers=headers
    ).json()
    assert created["is_minor"] is True

    clock.advance(days=45)
    headers = patient_bearer(patient_login(client, sms, PHONE_A))

    assert client.get(f"/profiles/{created['id']}", headers=headers).json()["is_minor"] is False
    listed = client.get("/profiles", headers=headers).json()["profiles"]
    assert [p["is_minor"] for p in listed if p["id"] == created["id"]] == [False]
