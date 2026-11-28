"""STF-08, STF-10, STF-11, STF-12: the admin access model and patient-record break-glass (D34).

Admins get configuration and aggregates only. Patient-level data is reachable only by a named
privacy officer, who must give a reason; the reason and the access are written to the audit log.
"""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from tests.factories import make_account, make_appointment
from tests.staff_helpers import audit_rows, bearer, login, make_staff

REASON = "Complaint 123: patient disputes a cancellation; checking the appointment history."


def break_glass_url(profile_id: int) -> str:
    return f"/privacy/break-glass/profiles/{profile_id}"


@pytest.fixture
def patient(seeded_db):
    """One verified account with a self profile and one confirmed appointment."""
    with seeded_db.begin() as conn:
        account_id, profile_id = make_account(conn)
        appointment_id = make_appointment(
            conn,
            account_id=account_id,
            profile_id=profile_id,
            start_at=datetime(2026, 3, 9, 20, 30, tzinfo=UTC),  # 02:00 on 10 March in IST
        )
    return {"account_id": account_id, "profile_id": profile_id, "appointment_id": appointment_id}


def privacy_routes(client) -> list[tuple[str, str]]:
    """Every (method, path template) the app publishes under /privacy/."""
    paths = client.app.openapi()["paths"]
    routes = [
        (method.upper(), path)
        for path, operations in paths.items()
        if path.startswith("/privacy/")
        for method in operations
    ]
    assert routes, "the break-glass routes are mounted under /privacy"
    return routes


def test_stf10_break_glass_without_a_reason_is_refused(client, db, settings, clock, patient):
    officer = make_staff(db, settings, role="privacy_officer")
    session = login(client, clock, officer)
    url = break_glass_url(patient["profile_id"])

    for body in (None, {}, {"reason": ""}, {"reason": "   "}):
        response = client.post(url, json=body, headers=bearer(session))
        assert response.status_code == 422
        assert "profile" not in response.text and "Test Patient" not in response.text

    assert audit_rows(db, "privacy.break_glass_access") == []


def test_stf11_break_glass_with_a_reason_grants_access_and_audits_it(
    client, db, settings, clock, patient
):
    officer = make_staff(db, settings, role="privacy_officer")
    session = login(client, clock, officer)

    response = client.post(
        break_glass_url(patient["profile_id"]), json={"reason": REASON}, headers=bearer(session)
    )

    assert response.status_code == 200, response.text
    record = response.json()
    assert record["profile"]["id"] == patient["profile_id"]
    assert record["profile"]["name"] == "Test Patient"
    assert record["account"]["phone"] == "+910000000001"
    (appointment,) = record["appointments"]
    assert appointment["id"] == patient["appointment_id"]
    assert appointment["status"] == "confirmed"
    # Shown in the branch timezone, with the full date (the overnight shift crosses midnight).
    assert appointment["start_at"].startswith("2026-03-10T02:00:00+05:30")

    (entry,) = audit_rows(db, "privacy.break_glass_access")
    assert entry.actor == f"user:{officer.id}"
    assert entry.entity == "patient_profile" and entry.entity_id == str(patient["profile_id"])
    assert entry.after["reason"] == REASON
    assert entry.after["found"] is True
    # The audit entry names what was opened, never the patient's details.
    assert "Test Patient" not in str(entry.after) and "+910000000001" not in str(entry.after)


def test_stf11_every_access_is_audited_with_its_own_reason(client, db, settings, clock, patient):
    officer = make_staff(db, settings, role="privacy_officer")
    session = login(client, clock, officer)
    url = break_glass_url(patient["profile_id"])

    for reason in ("First reason for the check.", "Second reason for the check."):
        assert client.post(url, json={"reason": reason}, headers=bearer(session)).status_code == 200

    reasons = [row.after["reason"] for row in audit_rows(db, "privacy.break_glass_access")]
    assert reasons == ["First reason for the check.", "Second reason for the check."]


def test_stf11_an_unknown_profile_is_not_found_and_the_attempt_is_audited(
    client, db, settings, clock, patient
):
    officer = make_staff(db, settings, role="privacy_officer")
    session = login(client, clock, officer)

    response = client.post(
        break_glass_url(999_999), json={"reason": REASON}, headers=bearer(session)
    )

    assert response.status_code == 404
    (entry,) = audit_rows(db, "privacy.break_glass_access")
    assert entry.entity_id == "999999" and entry.after["found"] is False


def test_stf12_a_normal_admin_cannot_use_break_glass(client, db, settings, clock, patient):
    admin = make_staff(db, settings, role="admin")
    session = login(client, clock, admin)

    response = client.post(
        break_glass_url(patient["profile_id"]), json={"reason": REASON}, headers=bearer(session)
    )

    assert response.status_code == 403
    assert "Test Patient" not in response.text
    assert audit_rows(db, "privacy.break_glass_access") == []


def test_stf08_admin_cannot_reach_patient_level_data_on_any_privacy_route(
    client, db, settings, clock, patient
):
    admin = make_staff(db, settings, role="admin")
    session = login(client, clock, admin)

    for method, template in privacy_routes(client):
        path = template.replace("{profile_id}", str(patient["profile_id"]))
        response = client.request(method, path, json={"reason": REASON}, headers=bearer(session))
        assert response.status_code == 403, (method, path, response.text)
        assert "Test Patient" not in response.text


@pytest.mark.parametrize(
    "path",
    [
        "/admin/patients/{p}",
        "/admin/profiles/{p}",
        "/admin/appointments",
        "/admin/transcripts/{p}",
        "/staff/patients/{p}",
        "/staff/profiles/{p}",
        "/staff/transcripts/{p}",
    ],
)
def test_stf08_admin_has_no_patient_level_route_to_ask_for(
    client, db, settings, clock, patient, path
):
    admin = make_staff(db, settings, role="admin")
    session = login(client, clock, admin)

    for method in ("GET", "POST"):
        response = client.request(
            method,
            path.format(p=patient["profile_id"]),
            json={"reason": REASON},
            headers=bearer(session),
        )
        assert response.status_code in (403, 404, 405)
        assert "Test Patient" not in response.text


def test_front_desk_and_visitors_cannot_use_break_glass(client, db, settings, clock, patient):
    desk = make_staff(db, settings)
    session = login(client, clock, desk)
    url = break_glass_url(patient["profile_id"])
    body = {"reason": REASON}

    assert client.post(url, json=body, headers=bearer(session)).status_code == 403
    assert client.post(url, json=body).status_code == 401
    assert client.post(url, json=body, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert audit_rows(db, "privacy.break_glass_access") == []


def test_a_patient_session_cannot_use_break_glass(client, db, settings, clock, sms, patient):
    from tests.auth_helpers import PHONE_B
    from tests.auth_helpers import bearer as patient_bearer
    from tests.auth_helpers import login as patient_login

    session = patient_login(client, sms, PHONE_B)
    response = client.post(
        break_glass_url(patient["profile_id"]),
        json={"reason": REASON},
        headers=patient_bearer(session),
    )

    assert response.status_code == 401
    assert audit_rows(db, "privacy.break_glass_access") == []


def test_break_glass_minor_flag_follows_the_birthday_not_the_stored_column(
    client, db, settings, clock, patient
):
    birth = clock.now().date().replace(year=clock.now().year - 18) + timedelta(days=30)
    with db.begin() as conn:
        # The stored column stays true: only the date of birth and the clock may decide.
        conn.execute(
            text(
                "UPDATE patient_profiles SET relationship = 'child', date_of_birth = :d, "
                "is_minor = true, "
                "guardian_consent_at = :c WHERE id = :i"
            ),
            {"d": birth, "c": clock.now(), "i": patient["profile_id"]},
        )
    officer = make_staff(db, settings, role="privacy_officer")
    url = break_glass_url(patient["profile_id"])

    before = client.post(
        url, json={"reason": REASON}, headers=bearer(login(client, clock, officer))
    ).json()
    clock.advance(days=45)
    after = client.post(
        url, json={"reason": REASON}, headers=bearer(login(client, clock, officer))
    ).json()

    assert before["profile"]["is_minor"] is True
    assert after["profile"]["is_minor"] is False
