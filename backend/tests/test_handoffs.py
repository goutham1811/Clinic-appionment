"""Handoff backend (plan sections 6 and 8.6, HND-01 to HND-12).

Seed data: two branches whose desk is staffed daily 08:00 to 20:00 IST. The test clock starts
on Monday 2026-03-02 at 09:00 IST, so the desk is open. Phones are obvious fakes and the SMS
provider is the fake one.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.handoffs import close_silent_handoffs
from app.jobs.retention import run_retention
from tests.auth_helpers import bearer as patient_bearer
from tests.auth_helpers import login as patient_login
from tests.auth_helpers import phone
from tests.staff_helpers import audit_rows, make_staff
from tests.staff_helpers import bearer as staff_bearer
from tests.staff_helpers import login as staff_login

REPLY_TEXT = "Please bring your previous report, the doctor will see you at noon."
NUDGE_WORDS = ("reply", "clinic")


@dataclass
class Patient:
    headers: dict
    phone: str
    account_id: int


def branches(db) -> list:
    with db.connect() as conn:
        return conn.execute(text("SELECT id, phone FROM branches ORDER BY id")).all()


def sign_in(client, sms, n: int = 1) -> Patient:
    session = patient_login(client, sms, phone(n))
    headers = patient_bearer(session)
    account_id = client.get("/auth/session", headers=headers).json()["account_id"]
    return Patient(headers, phone(n), account_id)


def allow_sms(db, account_id: int, allowed: bool = True) -> None:
    with db.begin() as conn:
        conn.execute(
            text("UPDATE patient_accounts SET consent_flags = CAST(:f AS jsonb) WHERE id = :a"),
            {"f": '{"sms": %s}' % ("true" if allowed else "false"), "a": account_id},
        )


def create(client, patient: Patient, branch_id: int, **overrides):
    body = {
        "branch_id": branch_id,
        "reason_code": "patient_request",
        "source_agent": "orchestrator",
        "summary": "Patient asked to speak to a person about a billing question.",
    }
    body.update(overrides)
    return client.post("/handoffs", json=body, headers=patient.headers)


def rows(db, query: str = "SELECT * FROM handoffs ORDER BY id") -> list:
    with db.connect() as conn:
        return conn.execute(text(query)).all()


def current(client, patient: Patient) -> dict:
    response = client.get("/handoffs/current", headers=patient.headers)
    assert response.status_code == 200, response.text
    return response.json()


def staff_for(db, settings, client, clock, branch_id: int) -> dict:
    user = make_staff(db, settings, branch_id=branch_id)
    return staff_bearer(staff_login(client, clock, user))


def reply(client, staff_headers: dict, handoff_id: int, body: str = REPLY_TEXT):
    return client.post(
        f"/staff/handoffs/{handoff_id}/reply", json={"body": body}, headers=staff_headers
    )


def ist(year, month, day, hour, minute=0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC) - timedelta(hours=5, minutes=30)


# ---------------------------------------------------------------------------------------------
# HND-01, HND-02: one open ticket per account
# ---------------------------------------------------------------------------------------------


def test_hnd01_a_verified_account_creates_one_open_ticket(seeded_db, client, sms, clock):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id

    response = create(client, patient, branch_id)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["created"] is True
    assert body["handoff"]["status"] == "open"
    assert body["handoff"]["priority"] == "normal"
    [row] = rows(seeded_db)
    assert row.id == body["handoff"]["id"]
    assert row.account_id == patient.account_id
    assert row.branch_id == branch_id
    assert row.reason_code == "patient_request"
    assert row.source_agent == "orchestrator"
    assert row.summary.startswith("Patient asked to speak")
    assert row.status == "open"
    assert row.opened_at == clock.now()


def test_hnd01_the_identity_comes_from_the_session_not_the_request(seeded_db, client, sms):
    patient = sign_in(client, sms, 1)
    other = sign_in(client, sms, 2)
    response = create(client, patient, branches(seeded_db)[0].id, account_id=other.account_id)
    assert response.status_code == 422  # no argument may name a patient
    assert rows(seeded_db) == []


def test_hnd01_the_reason_code_and_source_agent_must_be_known(seeded_db, client, sms):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    assert create(client, patient, branch_id, reason_code="chit_chat").status_code == 422
    assert create(client, patient, branch_id, source_agent="hacker").status_code == 422
    assert create(client, patient, branch_id, priority="critical").status_code == 422
    assert rows(seeded_db) == []


def test_hnd01_an_unknown_branch_is_refused(seeded_db, client, sms):
    patient = sign_in(client, sms)
    assert create(client, patient, 9999).status_code == 404
    assert rows(seeded_db) == []


def test_hnd01_the_branch_defaults_to_the_patients_preferred_branch(seeded_db, client, sms):
    patient = sign_in(client, sms)
    preferred = branches(seeded_db)[1].id
    with seeded_db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO patient_profiles (account_id, name, relationship, "
                "preferred_branch_id) VALUES (:a, 'Test Patient', 'self', :b)"
            ),
            {"a": patient.account_id, "b": preferred},
        )
    response = client.post(
        "/handoffs",
        json={"reason_code": "complaint", "source_agent": "faq", "summary": "A complaint."},
        headers=patient.headers,
    )
    assert response.status_code == 201, response.text
    assert rows(seeded_db)[0].branch_id == preferred


def test_hnd01_without_any_branch_the_patient_is_asked_for_one(seeded_db, client, sms):
    patient = sign_in(client, sms)
    response = client.post(
        "/handoffs",
        json={"reason_code": "complaint", "source_agent": "faq"},
        headers=patient.headers,
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "branch_required"


def test_hnd02_a_second_call_updates_the_open_ticket(seeded_db, client, sms):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    first = create(client, patient, branch_id).json()["handoff"]

    second = create(
        client,
        patient,
        branch_id,
        reason_code="complaint",
        source_agent="booking",
        summary="Now a complaint about a refund.",
    )

    assert second.status_code == 200, second.text
    assert second.json()["created"] is False
    assert second.json()["handoff"]["id"] == first["id"]
    [row] = rows(seeded_db)
    assert row.reason_code == "complaint"
    assert row.summary == "Now a complaint about a refund."
    assert row.status == "open"


def test_hnd02_another_device_of_the_same_account_updates_the_same_ticket(seeded_db, client, sms):
    first_device = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    first = create(client, first_device, branch_id).json()["handoff"]

    second_device = sign_in(client, sms)  # a fresh login of the same account
    second = create(client, second_device, branch_id)

    assert second.json()["handoff"]["id"] == first["id"]
    assert len(rows(seeded_db)) == 1


def test_hnd02_tickets_are_one_per_account_not_one_overall(seeded_db, client, sms):
    branch_id = branches(seeded_db)[0].id
    create(client, sign_in(client, sms, 1), branch_id)
    create(client, sign_in(client, sms, 2), branch_id)
    assert len(rows(seeded_db)) == 2


def test_a_repeat_call_does_not_move_an_open_ticket_to_another_branch(seeded_db, client, sms):
    patient = sign_in(client, sms)
    first_branch, second_branch = (b.id for b in branches(seeded_db))
    create(client, patient, first_branch)
    create(client, patient, second_branch)
    assert rows(seeded_db)[0].branch_id == first_branch


def test_a_repeat_call_with_an_invalid_branch_returns_the_open_ticket(seeded_db, client, sms):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    first = create(client, patient, branch_id)
    repeat = create(client, patient, 999_999)
    assert repeat.status_code == 200
    assert repeat.json()["handoff"]["id"] == first.json()["handoff"]["id"]
    assert [r.branch_id for r in rows(seeded_db)] == [branch_id]


def test_the_ticket_view_only_shows_the_patients_own_ticket(seeded_db, client, sms):
    branch_id = branches(seeded_db)[0].id
    create(client, sign_in(client, sms, 1), branch_id)
    stranger = sign_in(client, sms, 2)
    assert current(client, stranger)["handoff"] is None


# ---------------------------------------------------------------------------------------------
# HND-03: anonymous sessions cannot create a ticket
# ---------------------------------------------------------------------------------------------


def test_hnd03_an_anonymous_request_creates_no_ticket_and_gets_the_branch_phone(seeded_db, client):
    branch = branches(seeded_db)[0]
    response = client.post(
        "/handoffs",
        json={
            "branch_id": branch.id,
            "reason_code": "patient_request",
            "source_agent": "orchestrator",
        },
    )
    assert response.status_code == 401
    detail = response.json()["detail"]
    assert detail["code"] == "verification_required"
    assert detail["offer_otp"] is True
    assert detail["branches"] == [{"id": branch.id, "phone": branch.phone}]
    assert rows(seeded_db) == []


def test_hnd03_without_a_branch_every_branch_phone_is_returned(seeded_db, client):
    response = client.post(
        "/handoffs", json={"reason_code": "patient_request", "source_agent": "faq"}
    )
    assert response.status_code == 401
    phones = {b["phone"] for b in response.json()["detail"]["branches"]}
    assert phones == {b.phone for b in branches(seeded_db)}
    assert rows(seeded_db) == []


def test_hnd03_an_unknown_token_is_treated_as_anonymous(seeded_db, client):
    response = client.post(
        "/handoffs",
        json={"reason_code": "patient_request", "source_agent": "faq"},
        headers={"Authorization": "Bearer not-a-real-token"},
    )
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "verification_required"
    assert rows(seeded_db) == []


def test_an_expired_session_is_asked_to_verify_again(seeded_db, client, sms, clock):
    patient = sign_in(client, sms)
    clock.advance(minutes=31)
    response = create(client, patient, branches(seeded_db)[0].id)
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "session_expired"
    assert rows(seeded_db) == []


def test_an_unverified_account_cannot_open_a_ticket(seeded_db, client, sms):
    patient = sign_in(client, sms)
    with seeded_db.begin() as conn:
        conn.execute(text("UPDATE patient_accounts SET verified = false"))
    response = create(client, patient, branches(seeded_db)[0].id)
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "verification_required"
    assert rows(seeded_db) == []


def test_the_patient_routes_need_a_session(seeded_db, client):
    assert client.get("/handoffs/current").status_code == 401
    assert client.get("/handoffs/current/messages").status_code == 401
    assert client.post("/handoffs/current/messages", json={"body": "hi"}).status_code == 401
    assert client.post("/handoffs/current/never-mind").status_code == 401


# ---------------------------------------------------------------------------------------------
# HND-04: urgent priority
# ---------------------------------------------------------------------------------------------


def test_hnd04_an_urgent_handoff_has_urgent_priority(seeded_db, client, sms):
    patient = sign_in(client, sms)
    response = create(
        client, patient, branches(seeded_db)[0].id, reason_code="urgent", priority="urgent"
    )
    assert response.status_code == 201
    assert response.json()["handoff"]["priority"] == "urgent"
    assert rows(seeded_db)[0].priority == "urgent"


def test_a_repeat_call_can_raise_priority_but_never_lower_it(seeded_db, client, sms):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    create(client, patient, branch_id)
    create(client, patient, branch_id, reason_code="urgent", priority="urgent")
    assert rows(seeded_db)[0].priority == "urgent"
    create(client, patient, branch_id, priority="normal")
    assert rows(seeded_db)[0].priority == "urgent"
    assert len(rows(seeded_db)) == 1


# ---------------------------------------------------------------------------------------------
# HND-05: outside staffed hours
# ---------------------------------------------------------------------------------------------


def test_hnd05_outside_staffed_hours_the_message_names_the_next_opening(
    seeded_db, client, sms, clock
):
    clock.set(ist(2026, 3, 2, 22, 0))  # Monday night, desk closed
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]

    response = create(client, patient, branch.id)

    assert response.status_code == 201
    desk = response.json()["desk"]
    assert desk["staffed"] is False
    assert desk["next_opens_at"] == "2026-03-03T02:30:00Z"  # 08:00 IST on Tuesday
    assert desk["branch_phone"] == branch.phone
    assert "Tuesday 3 March 2026" in desk["message"]  # the full date, not only the time
    assert "08:00" in desk["message"]
    assert branch.phone in desk["message"]
    assert "reply within" not in desk["message"].lower()  # no more specific promise
    [row] = rows(seeded_db)
    assert row.queued_for == datetime(2026, 3, 3, 2, 30, tzinfo=UTC)  # queued for that shift


def test_hnd05_before_opening_the_same_morning_names_that_day(seeded_db, client, sms, clock):
    clock.set(ist(2026, 3, 3, 3, 0))  # 03:00 on Tuesday
    patient = sign_in(client, sms)
    desk = create(client, patient, branches(seeded_db)[0].id).json()["desk"]
    assert desk["next_opens_at"] == "2026-03-03T02:30:00Z"
    assert "Tuesday 3 March 2026" in desk["message"]


def test_hnd05_during_staffed_hours_the_ticket_is_not_queued(seeded_db, client, sms):
    patient = sign_in(client, sms)
    response = create(client, patient, branches(seeded_db)[0].id)
    desk = response.json()["desk"]
    assert desk["staffed"] is True
    assert desk["next_opens_at"] is None
    assert rows(seeded_db)[0].queued_for is None


def test_hnd05_a_branch_with_no_staffed_hours_promises_nothing(seeded_db, client, sms):
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]
    with seeded_db.begin() as conn:
        conn.execute(text("UPDATE branches SET staffed_hours = '{}'"))
    desk = create(client, patient, branch.id).json()["desk"]
    assert desk["staffed"] is False
    assert desk["next_opens_at"] is None
    assert branch.phone in desk["message"]


# ---------------------------------------------------------------------------------------------
# HND-06: 15-minute fallback
# ---------------------------------------------------------------------------------------------


def test_hnd06_unanswered_for_15_minutes_shows_the_branch_phone(seeded_db, client, sms, clock):
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]
    create(client, patient, branch.id)

    clock.advance(minutes=14)
    assert current(client, patient)["fallback"] is None

    clock.advance(minutes=1)
    fallback = current(client, patient)["fallback"]
    assert fallback["branch_phone"] == branch.phone
    assert branch.phone in fallback["message"]
    assert "112" not in fallback["message"]  # the 112/108 line is for urgent tickets (D52)


def test_116_the_fallback_does_not_fire_after_the_desk_has_closed(seeded_db, client, sms, clock):
    clock.set(ist(2026, 3, 2, 19, 50))  # desk open until 20:00
    patient = sign_in(client, sms)
    create(client, patient, branches(seeded_db)[0].id)

    clock.set(ist(2026, 3, 2, 20, 5))  # 15 minutes have passed, but the desk is now closed
    assert current(client, patient)["fallback"] is None


def test_hnd06_an_answered_ticket_has_no_fallback(seeded_db, client, sms, clock, settings):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    clock.advance(minutes=10)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    assert reply(client, staff, handoff_id).status_code == 201

    clock.advance(minutes=10)
    assert current(client, patient)["fallback"] is None


def test_hnd06_the_fifteen_minutes_start_when_the_desk_opens_for_a_queued_ticket(
    seeded_db, client, sms, clock
):
    clock.set(ist(2026, 3, 2, 22, 0))
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]
    create(client, patient, branch.id)

    clock.set(ist(2026, 3, 3, 8, 14))  # one minute before the desk has had 15 minutes
    patient = sign_in(client, sms)
    assert current(client, patient)["fallback"] is None

    clock.set(ist(2026, 3, 3, 8, 15))
    assert current(client, patient)["fallback"]["branch_phone"] == branch.phone


def test_hnd18_an_urgent_fallback_keeps_the_emergency_line(seeded_db, client, sms, clock):
    patient = sign_in(client, sms)
    create(client, patient, branches(seeded_db)[0].id, reason_code="urgent", priority="urgent")
    clock.advance(minutes=15)
    fallback = current(client, patient)["fallback"]
    assert "112" in fallback["message"] and "108" in fallback["message"]


def test_the_current_view_reports_whether_the_assistant_is_handling_the_thread(
    seeded_db, client, sms
):
    patient = sign_in(client, sms)
    assert current(client, patient) == {
        "handoff": None,
        "assistant_active": True,
        "desk": None,
        "fallback": None,
    }
    create(client, patient, branches(seeded_db)[0].id)
    view = current(client, patient)
    assert view["assistant_active"] is False  # the AI stays out of the thread while it is open
    assert view["handoff"]["status"] == "open"
    assert view["desk"]["staffed"] is True


# ---------------------------------------------------------------------------------------------
# HND-07, HND-08, HND-09: staff reply, the content-free SMS nudge and the way back in
# ---------------------------------------------------------------------------------------------


def away_patient_with_ticket(seeded_db, client, sms, clock, settings, *, consent):
    patient = sign_in(client, sms)
    allow_sms(seeded_db, patient.account_id, consent)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    clock.advance(minutes=45)  # the patient closed the chat; the session has timed out
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    return patient, handoff_id, staff


def test_hnd07_a_reply_to_an_away_patient_sends_a_content_free_sms(
    seeded_db, client, sms, clock, settings
):
    patient, handoff_id, staff = away_patient_with_ticket(
        seeded_db, client, sms, clock, settings, consent=True
    )
    sms.clear()

    assert reply(client, staff, handoff_id).status_code == 201

    [nudge] = [m for m in sms.sent if m.to == patient.phone]
    assert all(word in nudge.body.lower() for word in NUDGE_WORDS)
    assert REPLY_TEXT not in nudge.body
    assert "report" not in nudge.body and "noon" not in nudge.body  # no reply text at all
    assert "http" in nudge.body  # the link back into the chat


def test_hnd07_the_nudge_is_recorded_without_content(seeded_db, client, sms, clock, settings):
    patient, handoff_id, staff = away_patient_with_ticket(
        seeded_db, client, sms, clock, settings, consent=True
    )
    reply(client, staff, handoff_id)
    [note] = rows(seeded_db, "SELECT * FROM notifications")
    assert (note.account_id, note.type, note.channel, note.status) == (
        patient.account_id,
        "handoff_reply",
        "sms",
        "sent",
    )
    assert note.sent_at == clock.now()


def test_hnd07_no_nudge_while_the_patients_chat_is_open(seeded_db, client, sms, clock, settings):
    patient = sign_in(client, sms)
    allow_sms(seeded_db, patient.account_id)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    clock.advance(minutes=20)
    current(client, patient)  # the open chat keeps polling, which keeps the session alive
    clock.advance(minutes=20)
    current(client, patient)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    sms.clear()

    assert reply(client, staff, handoff_id).status_code == 201

    assert sms.sent == []


def test_hnd07_a_failing_sms_provider_does_not_lose_the_reply(
    seeded_db, client, sms, clock, settings, monkeypatch
):
    patient, handoff_id, staff = away_patient_with_ticket(
        seeded_db, client, sms, clock, settings, consent=True
    )

    def broken(to, body):
        raise RuntimeError("provider down")

    monkeypatch.setattr(sms, "send", broken)

    assert reply(client, staff, handoff_id).status_code == 201
    [note] = rows(seeded_db, "SELECT * FROM notifications")
    assert note.status == "failed"
    assert len(rows(seeded_db, "SELECT * FROM handoff_messages")) == 1


def test_hnd08_without_consent_no_sms_is_sent(seeded_db, client, sms, clock, settings):
    patient, handoff_id, staff = away_patient_with_ticket(
        seeded_db, client, sms, clock, settings, consent=False
    )
    sms.clear()

    assert reply(client, staff, handoff_id).status_code == 201

    assert sms.sent == []
    assert rows(seeded_db, "SELECT * FROM notifications") == []


def test_hnd08_an_account_that_never_gave_consent_gets_no_sms(
    seeded_db, client, sms, clock, settings
):
    patient = sign_in(client, sms)  # consent_flags is still the empty default
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    clock.advance(minutes=45)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    sms.clear()
    reply(client, staff, handoff_id)
    assert sms.sent == []


@pytest.mark.parametrize("blank", ["", "   "])
def test_hnd07_a_blank_phone_gets_no_nudge(seeded_db, client, sms, clock, settings, blank):
    patient, handoff_id, staff = away_patient_with_ticket(
        seeded_db, client, sms, clock, settings, consent=True
    )
    with seeded_db.begin() as conn:
        conn.execute(
            text("UPDATE patient_accounts SET phone = :p WHERE id = :a"),
            {"p": blank, "a": patient.account_id},
        )
    sms.clear()

    assert reply(client, staff, handoff_id).status_code == 201

    assert sms.sent == []
    assert rows(seeded_db, "SELECT * FROM notifications") == []


def test_hnd08_the_nudge_asks_the_one_consent_rule(
    seeded_db, client, sms, clock, settings, monkeypatch
):
    """The nudge decides consent through ``app.consent.consents_to_sms``, the rule every SMS
    uses, not a copy of it: when that rule says no, nothing goes out even with the flag set."""
    import app.consent
    import app.handoffs

    assert app.handoffs.consents_to_sms is app.consent.consents_to_sms
    asked = []

    def refuse(channel, flags):
        asked.append((channel, flags))
        return False

    monkeypatch.setattr(app.handoffs, "consents_to_sms", refuse)
    patient, handoff_id, staff = away_patient_with_ticket(
        seeded_db, client, sms, clock, settings, consent=True
    )
    sms.clear()

    assert reply(client, staff, handoff_id).status_code == 201

    assert asked == [("sms", {"sms": True})]
    assert sms.sent == []
    assert rows(seeded_db, "SELECT * FROM notifications") == []


def test_hnd09_the_link_starts_a_fresh_session_where_the_reply_is_visible(
    seeded_db, client, sms, clock, settings
):
    patient, handoff_id, staff = away_patient_with_ticket(
        seeded_db, client, sms, clock, settings, consent=True
    )
    reply(client, staff, handoff_id)

    # The old session is gone; the patient has to verify again.
    assert client.get("/handoffs/current/messages", headers=patient.headers).status_code == 401

    fresh = sign_in(client, sms)  # opening the link starts an OTP login
    messages = client.get("/handoffs/current/messages", headers=fresh.headers).json()["messages"]
    assert [(m["sender"], m["body"]) for m in messages] == [("staff", REPLY_TEXT)]
    assert current(client, fresh)["handoff"]["id"] == handoff_id


# ---------------------------------------------------------------------------------------------
# HND-10: auto-close after 24 hours of patient silence
# ---------------------------------------------------------------------------------------------


def test_hnd10_a_normal_ticket_closes_after_24_hours_of_silence(seeded_db, client, sms, clock):
    patient = sign_in(client, sms)
    create(client, patient, branches(seeded_db)[0].id)

    clock.advance(hours=23, minutes=59)
    assert close_silent_handoffs(seeded_db, clock.now()) == 0
    assert rows(seeded_db)[0].status == "open"

    clock.advance(minutes=1)
    assert close_silent_handoffs(seeded_db, clock.now()) == 1
    [row] = rows(seeded_db)
    assert row.status == "closed"
    assert row.outcome == "auto_closed"
    assert row.closed_at == clock.now()
    assert current(client, sign_in(client, sms))["handoff"] is None


def test_hnd10_patient_activity_restarts_the_24_hours(seeded_db, client, sms, clock):
    patient = sign_in(client, sms)
    create(client, patient, branches(seeded_db)[0].id)
    clock.advance(hours=20)
    patient = sign_in(client, sms)
    assert (
        client.post(
            "/handoffs/current/messages", json={"body": "Any news?"}, headers=patient.headers
        ).status_code
        == 201
    )

    clock.advance(hours=23)  # 43 hours after opening, 23 after the last patient message
    assert close_silent_handoffs(seeded_db, clock.now()) == 0
    clock.advance(hours=1)
    assert close_silent_handoffs(seeded_db, clock.now()) == 1


def test_hnd10_a_staff_reply_does_not_count_as_patient_activity(
    seeded_db, client, sms, clock, settings
):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    clock.advance(hours=12)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    reply(client, staff, handoff_id)

    clock.advance(hours=12)
    assert close_silent_handoffs(seeded_db, clock.now()) == 1


def test_hnd10_an_unacknowledged_urgent_ticket_is_not_auto_closed(seeded_db, client, sms, clock):
    # Urgent tickets wait for staff acknowledgement before they can auto-close (D52); the
    # acknowledgement itself is covered in test_urgent_escalation.py (HND-15).
    patient = sign_in(client, sms)
    create(client, patient, branches(seeded_db)[0].id, reason_code="urgent", priority="urgent")
    clock.advance(days=3)
    assert close_silent_handoffs(seeded_db, clock.now()) == 0
    assert rows(seeded_db)[0].status == "open"


def test_hnd10_closed_tickets_are_left_alone_and_the_account_can_open_a_new_one(
    seeded_db, client, sms, clock
):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    first = create(client, patient, branch_id).json()["handoff"]["id"]
    clock.advance(hours=25)
    close_silent_handoffs(seeded_db, clock.now())
    closed_at = rows(seeded_db)[0].closed_at
    clock.advance(hours=25)
    assert close_silent_handoffs(seeded_db, clock.now()) == 0
    assert rows(seeded_db)[0].closed_at == closed_at

    patient = sign_in(client, sms)
    second = create(client, patient, branch_id)
    assert second.status_code == 201
    assert second.json()["handoff"]["id"] != first


def test_hnd10_auto_close_is_audited_without_text(seeded_db, client, sms, clock):
    patient = sign_in(client, sms)
    create(client, patient, branches(seeded_db)[0].id)
    clock.advance(hours=24)
    close_silent_handoffs(seeded_db, clock.now())
    [entry] = audit_rows(seeded_db, "handoff.auto_close")
    assert entry.actor == "system"
    assert entry.entity == "handoff"
    assert "summary" not in str(entry.after)


def test_the_auto_close_job_is_a_scheduled_task():
    from app.jobs.celery_app import celery_app

    assert "clinic.handoff_autoclose" in celery_app.tasks
    assert "handoff-autoclose" in celery_app.conf.beat_schedule


# ---------------------------------------------------------------------------------------------
# HND-11: "never mind"
# ---------------------------------------------------------------------------------------------


def test_hnd11_never_mind_closes_the_ticket_and_the_assistant_resumes(
    seeded_db, client, sms, clock
):
    patient = sign_in(client, sms)
    create(client, patient, branches(seeded_db)[0].id)
    clock.advance(minutes=3)

    response = client.post("/handoffs/current/never-mind", headers=patient.headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"status": "closed", "assistant_active": True}
    [row] = rows(seeded_db)
    assert (row.status, row.outcome, row.closed_at) == ("closed", "patient_never_mind", clock.now())
    view = current(client, patient)
    assert view["handoff"] is None
    assert view["assistant_active"] is True


def test_hnd11_after_never_mind_a_new_ticket_can_be_opened(seeded_db, client, sms):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    first = create(client, patient, branch_id).json()["handoff"]["id"]
    client.post("/handoffs/current/never-mind", headers=patient.headers)
    second = create(client, patient, branch_id)
    assert second.status_code == 201
    assert second.json()["handoff"]["id"] != first


def test_hnd11_never_mind_with_no_open_ticket_is_a_not_found(seeded_db, client, sms):
    patient = sign_in(client, sms)
    response = client.post("/handoffs/current/never-mind", headers=patient.headers)
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "no_open_handoff"


def test_hnd11_never_mind_only_closes_the_callers_own_ticket(seeded_db, client, sms):
    branch_id = branches(seeded_db)[0].id
    create(client, sign_in(client, sms, 1), branch_id)
    stranger = sign_in(client, sms, 2)
    assert client.post("/handoffs/current/never-mind", headers=stranger.headers).status_code == 404
    assert rows(seeded_db)[0].status == "open"


# ---------------------------------------------------------------------------------------------
# HND-12: first response
# ---------------------------------------------------------------------------------------------


def test_hnd12_the_first_staff_reply_sets_first_response_at_and_a_metric(
    seeded_db, client, sms, clock, settings
):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    clock.advance(minutes=7)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    replied_at = clock.now()

    assert reply(client, staff, handoff_id).status_code == 201

    assert rows(seeded_db)[0].first_response_at == replied_at
    metrics = client.app.state.metrics
    assert metrics.get("handoff_first_response") == 1
    assert metrics.get("handoff_first_response_seconds") == 7 * 60


def test_hnd12_a_second_reply_leaves_first_response_at_alone(
    seeded_db, client, sms, clock, settings
):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    clock.advance(minutes=7)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    first_reply_at = clock.now()
    reply(client, staff, handoff_id)
    clock.advance(minutes=5)
    reply(client, staff, handoff_id, "One more thing.")

    assert rows(seeded_db)[0].first_response_at == first_reply_at
    assert client.app.state.metrics.get("handoff_first_response") == 1
    assert len(rows(seeded_db, "SELECT * FROM handoff_messages")) == 2


# ---------------------------------------------------------------------------------------------
# Staff reply rules and the patient's side of the thread
# ---------------------------------------------------------------------------------------------


def test_staff_can_only_reply_to_tickets_of_their_own_branch(
    seeded_db, client, sms, clock, settings
):
    first_branch, second_branch = (b.id for b in branches(seeded_db))
    patient = sign_in(client, sms)
    handoff_id = create(client, patient, first_branch).json()["handoff"]["id"]
    elsewhere = staff_for(seeded_db, settings, client, clock, second_branch)

    assert reply(client, elsewhere, handoff_id).status_code == 404
    assert rows(seeded_db, "SELECT * FROM handoff_messages") == []
    assert rows(seeded_db)[0].first_response_at is None


def test_only_staff_can_reply(seeded_db, client, sms, clock, settings):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    url = f"/staff/handoffs/{handoff_id}/reply"

    assert client.post(url, json={"body": "hi"}).status_code == 401
    # A patient token never opens a staff route.
    assert client.post(url, json={"body": "hi"}, headers=patient.headers).status_code == 401
    admin = make_staff(seeded_db, settings, role="admin")
    admin_headers = staff_bearer(staff_login(client, clock, admin))
    assert client.post(url, json={"body": "hi"}, headers=admin_headers).status_code == 403
    assert rows(seeded_db, "SELECT * FROM handoff_messages") == []


def test_a_reply_to_a_closed_ticket_is_refused(seeded_db, client, sms, clock, settings):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    client.post("/handoffs/current/never-mind", headers=patient.headers)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)

    response = reply(client, staff, handoff_id)

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "handoff_closed"


def test_a_reply_to_an_unknown_ticket_is_a_not_found(seeded_db, client, clock, settings):
    staff = staff_for(seeded_db, settings, client, clock, branches(seeded_db)[0].id)
    assert reply(client, staff, 424242).status_code == 404


@pytest.mark.parametrize("body", ["", "   ", "x" * 2001])
def test_a_reply_must_have_text_of_a_sane_length(seeded_db, client, sms, clock, settings, body):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    assert reply(client, staff, handoff_id, body).status_code == 422


def test_the_patient_sees_both_sides_of_the_thread_in_order(
    seeded_db, client, sms, clock, settings
):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    staff = staff_for(seeded_db, settings, client, clock, branch_id)

    client.post("/handoffs/current/messages", json={"body": "Hello?"}, headers=patient.headers)
    clock.advance(minutes=1)
    reply(client, staff, handoff_id, "Hello, how can we help?")
    clock.advance(minutes=1)
    current(client, patient)  # keep the session alive
    client.post(
        "/handoffs/current/messages", json={"body": "A billing question."}, headers=patient.headers
    )

    messages = client.get("/handoffs/current/messages", headers=patient.headers).json()["messages"]
    assert [(m["sender"], m["body"]) for m in messages] == [
        ("patient", "Hello?"),
        ("staff", "Hello, how can we help?"),
        ("patient", "A billing question."),
    ]
    assert all(m["created_at"].endswith("Z") for m in messages)


def test_a_patient_message_needs_an_open_ticket(seeded_db, client, sms):
    patient = sign_in(client, sms)
    response = client.post(
        "/handoffs/current/messages", json={"body": "Hello?"}, headers=patient.headers
    )
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "no_open_handoff"


def test_a_patient_never_sees_another_accounts_thread(seeded_db, client, sms, clock, settings):
    first_branch = branches(seeded_db)[0].id
    owner = sign_in(client, sms, 1)
    handoff_id = create(client, owner, first_branch).json()["handoff"]["id"]
    staff = staff_for(seeded_db, settings, client, clock, first_branch)
    reply(client, staff, handoff_id)
    stranger = sign_in(client, sms, 2)
    response = client.get("/handoffs/current/messages", headers=stranger.headers)
    assert response.json()["messages"] == []


# ---------------------------------------------------------------------------------------------
# Audit, privacy and retention
# ---------------------------------------------------------------------------------------------


def test_creating_and_replying_are_audited_without_message_text(
    seeded_db, client, sms, clock, settings
):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    reply(client, staff, handoff_id)

    created = audit_rows(seeded_db, "handoff.create")
    replied = audit_rows(seeded_db, "handoff.staff_reply")
    assert len(created) == len(replied) == 1
    assert created[0].entity_id == replied[0].entity_id == str(handoff_id)
    assert replied[0].actor.startswith("user:")
    everything = " ".join(str(r) for r in created + replied)
    assert REPLY_TEXT not in everything and "billing question" not in everything


def test_a_repeat_call_is_audited_as_an_update(seeded_db, client, sms):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    create(client, patient, branch_id)
    create(client, patient, branch_id, priority="urgent", reason_code="urgent")
    [entry] = audit_rows(seeded_db, "handoff.update")
    assert entry.before["priority"] == "normal"
    assert entry.after["priority"] == "urgent"


def test_handoff_thread_text_goes_with_the_summary_after_90_days(
    seeded_db, client, sms, clock, settings
):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    reply(client, staff, handoff_id)
    client.post("/handoffs/current/never-mind", headers=patient.headers)

    clock.advance(days=89)
    run_retention(seeded_db, clock.now())
    assert len(rows(seeded_db, "SELECT * FROM handoff_messages")) == 1

    clock.advance(days=2)
    run_retention(seeded_db, clock.now())
    assert rows(seeded_db, "SELECT * FROM handoff_messages") == []
    [row] = rows(seeded_db)
    assert row.summary is None  # the metadata stays for 3 years, the text does not
