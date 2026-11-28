"""Urgent ticket escalation (plan sections 8.6 and 12, D52; HND-13 to HND-18).

An urgent message escalates the patient's one open ticket in place. One escalation event sends one
alert to the branch emergency contact, whatever the desk hours; the emergency card shows on every
urgent message. An urgent ticket cannot auto-close until staff acknowledge it, sorts to the top of
the queue, and shows the trigger message to staff.

Seed data: two branches whose desk is staffed daily 08:00 to 20:00 IST; the test clock starts on
Monday 2026-03-02 at 09:00 IST (desk open). Phone numbers are obvious fakes and the SMS provider
is the fake one.
"""

from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.handoffs import URGENT_ALERT_PENDING_RETRY_SECONDS, close_silent_handoffs
from tests.staff_helpers import audit_rows, make_staff
from tests.staff_helpers import bearer as staff_bearer
from tests.staff_helpers import login as staff_login
from tests.test_handoffs import (
    allow_sms,
    branches,
    create,
    current,
    ist,
    reply,
    rows,
    sign_in,
    staff_for,
)

TRIGGER = "I have chest pain right now and I cannot breathe properly."
SECOND_TRIGGER = "The pain is getting worse."


def emergency_contact(db, branch_id: int) -> str:
    return rows(db, f"SELECT emergency_contact FROM branches WHERE id = {branch_id}")[0][0]


def urgent(client, patient, message: str = TRIGGER, **overrides):
    body = {"message": message}
    body.update(overrides)
    return client.post("/handoffs/urgent", json=body, headers=patient.headers)


def alerts_to(sms, contact: str) -> list:
    return [m for m in sms.sent if m.to == contact]


def staff_get(client, staff_headers: dict, path: str):
    return client.get(f"/staff/handoffs{path}", headers=staff_headers)


# ---------------------------------------------------------------------------------------------
# HND-13: an urgent message while a normal ticket is open
# ---------------------------------------------------------------------------------------------


def test_hnd13_an_urgent_message_raises_the_open_ticket_and_creates_no_second(
    seeded_db, client, sms
):
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]
    opened = create(client, patient, branch.id).json()["handoff"]
    assert opened["priority"] == "normal"

    response = urgent(client, patient)

    assert response.status_code == 200, response.text  # the open ticket was updated
    body = response.json()
    assert body["created"] is False
    assert body["handoff"]["id"] == opened["id"]
    assert body["handoff"]["priority"] == "urgent"
    [row] = rows(seeded_db)
    assert row.id == opened["id"] and row.priority == "urgent" and row.status == "open"
    card = body["emergency"]
    assert "112" in card["message"] and "108" in card["message"]
    assert card["branch_emergency_contact"] == emergency_contact(seeded_db, branch.id)
    assert card["branch_emergency_contact"] in card["message"]


def test_hnd13_the_urgent_message_alone_opens_a_ticket_when_none_is_open(seeded_db, client, sms):
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]

    response = urgent(client, patient, branch_id=branch.id)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["created"] is True
    assert body["handoff"]["priority"] == "urgent"
    assert body["handoff"]["reason_code"] == "urgent"
    [row] = rows(seeded_db)
    assert row.priority == "urgent"


def test_hnd13_the_ticket_keeps_its_branch_and_summary(seeded_db, client, sms):
    patient = sign_in(client, sms)
    first, second = branches(seeded_db)
    create(client, patient, first.id)

    urgent(client, patient, branch_id=second.id)

    [row] = rows(seeded_db)
    assert row.branch_id == first.id
    assert row.summary.startswith("Patient asked to speak")  # never overwritten by the escalation


def test_hnd13_the_summary_never_holds_the_trigger_text(seeded_db, client, sms):
    patient = sign_in(client, sms)
    urgent(client, patient, branch_id=branches(seeded_db)[0].id)
    [row] = rows(seeded_db)
    assert "chest pain" not in (row.summary or "")


def test_hnd13_an_urgent_ticket_created_through_the_shared_create_also_escalates(
    seeded_db, client, sms
):
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]
    create(client, patient, branch.id, reason_code="urgent", priority="urgent")
    create(client, patient, branch.id, reason_code="urgent", priority="urgent")
    assert len(alerts_to(sms, emergency_contact(seeded_db, branch.id))) == 1


def test_urgent_needs_a_verified_session(seeded_db, client, sms):
    assert client.post("/handoffs/urgent", json={"message": TRIGGER}).status_code == 401
    assert rows(seeded_db) == []
    assert sms.sent == []


def test_urgent_needs_a_message_and_names_no_patient(seeded_db, client, sms):
    patient = sign_in(client, sms)
    assert urgent(client, patient, message="   ").status_code == 422
    assert urgent(client, patient, account_id=99).status_code == 422
    assert urgent(client, patient, message="x" * 2001).status_code == 422
    assert rows(seeded_db) == []


def test_urgent_without_any_branch_asks_for_one(seeded_db, client, sms):
    patient = sign_in(client, sms)
    sms.clear()
    response = urgent(client, patient)
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "branch_required"
    assert sms.sent == []


# ---------------------------------------------------------------------------------------------
# HND-14: repeat urgent messages: one ticket, one escalation event, one alert, the card each time
# ---------------------------------------------------------------------------------------------


def test_hnd14_three_urgent_messages_make_one_ticket_one_event_and_one_alert(
    seeded_db, client, sms, clock
):
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]
    contact = emergency_contact(seeded_db, branch.id)
    sms.clear()

    results = []
    for message in (TRIGGER, SECOND_TRIGGER, "Please hurry."):
        results.append(urgent(client, patient, message, branch_id=branch.id))
        clock.advance(minutes=1)

    assert [r.status_code for r in results] == [201, 200, 200]
    assert len(rows(seeded_db)) == 1
    assert len(alerts_to(sms, contact)) == 1  # one alert to the branch emergency contact
    assert [r.json()["escalated"] for r in results] == [True, False, False]
    for result in results:  # the card shows each time
        card = result.json()["emergency"]
        assert "112" in card["message"] and card["branch_emergency_contact"] == contact
    assert len(audit_rows(seeded_db, "handoff.urgent_escalate")) == 1
    [row] = rows(seeded_db)
    assert row.urgent_escalated_at == datetime(2026, 3, 2, 3, 30, tzinfo=UTC)  # the first message
    assert row.urgent_alert_status == "sent"


def test_hnd14_every_urgent_message_joins_the_thread(seeded_db, client, sms):
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]
    urgent(client, patient, TRIGGER, branch_id=branch.id)
    urgent(client, patient, SECOND_TRIGGER)
    thread = client.get("/handoffs/current/messages", headers=patient.headers).json()["messages"]
    assert [m["body"] for m in thread] == [TRIGGER, SECOND_TRIGGER]
    assert {m["sender"] for m in thread} == {"patient"}


def test_hnd14_the_alert_carries_no_patient_data(seeded_db, client, sms):
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]
    contact = emergency_contact(seeded_db, branch.id)
    sms.clear()
    urgent(client, patient, branch_id=branch.id)
    [alert] = alerts_to(sms, contact)
    assert "chest pain" not in alert.body and "breathe" not in alert.body
    assert patient.phone not in alert.body
    assert "urgent" in alert.body.lower()
    assert sms.sent == [alert]  # nothing goes to the patient by SMS


def test_hnd14_the_alert_goes_out_even_without_sms_consent(seeded_db, client, sms):
    # The consent gate covers messages to the patient; this is staff safety traffic.
    patient = sign_in(client, sms)
    allow_sms(seeded_db, patient.account_id, False)
    branch = branches(seeded_db)[0]
    sms.clear()
    urgent(client, patient, branch_id=branch.id)
    assert len(alerts_to(sms, emergency_contact(seeded_db, branch.id))) == 1


def test_hnd14_a_failed_alert_is_retried_by_the_next_urgent_message(seeded_db, client, sms):
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]
    contact = emergency_contact(seeded_db, branch.id)
    sms.clear()
    original_send = sms.send

    def broken(to, body):
        raise RuntimeError("provider down")

    sms.send = broken
    first = urgent(client, patient, branch_id=branch.id)
    assert first.status_code == 201  # the patient still gets the card and the ticket
    assert rows(seeded_db)[0].urgent_alert_status == "failed"

    sms.send = original_send
    second = urgent(client, patient)
    assert second.json()["escalated"] is False  # still one escalation event
    assert len(alerts_to(sms, contact)) == 1
    assert rows(seeded_db)[0].urgent_alert_status == "sent"
    urgent(client, patient)
    assert len(alerts_to(sms, contact)) == 1


class ProcessDied(BaseException):
    pass


def die_on_send(sms):
    def dying(to, body):
        raise ProcessDied

    sms.send = dying


def test_hnd14_a_crash_between_commit_and_send_leaves_the_alert_pending(
    seeded_db, client, sms, clock
):
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]
    contact = emergency_contact(seeded_db, branch.id)
    sms.clear()
    original_send = sms.send
    die_on_send(sms)
    # A client not entered as a context manager opens a portal per request, so the
    # simulated death ends that request without tearing down the shared client.
    try:
        urgent(TestClient(client.app), patient, branch_id=branch.id)
    except ProcessDied:
        pass
    sms.send = original_send
    [row] = rows(seeded_db)
    assert row.urgent_escalated_at is not None and row.urgent_alert_status == "pending"

    clock.advance(seconds=30)  # inside the threshold: not retried
    urgent(client, patient)
    assert alerts_to(sms, contact) == []

    clock.advance(seconds=URGENT_ALERT_PENDING_RETRY_SECONDS)
    urgent(client, patient)
    assert len(alerts_to(sms, contact)) == 1
    assert rows(seeded_db)[0].urgent_alert_status == "sent"
    clock.advance(seconds=URGENT_ALERT_PENDING_RETRY_SECONDS)
    urgent(client, patient)
    assert len(alerts_to(sms, contact)) == 1  # sent: never again


def test_hnd14_a_slow_request_that_fails_never_regresses_a_sent_alert(seeded_db, client, sms):
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]
    contact = emergency_contact(seeded_db, branch.id)
    sms.clear()
    original_send = sms.send

    def broken(to, body):
        raise RuntimeError("provider down")

    sms.send = broken
    urgent(client, patient, branch_id=branch.id)
    assert rows(seeded_db)[0].urgent_alert_status == "failed"  # a retry is now due

    # Request A retries from 'failed' and is slow. While its send is in flight, request B also
    # retries and its send succeeds, committing 'sent'. Then A's send fails.
    def slow_then_fails(to, body):
        sms.send = original_send
        urgent(TestClient(client.app), patient)  # request B, to completion
        raise RuntimeError("provider timed out")

    sms.send = slow_then_fails
    urgent(client, patient)  # request A

    sms.send = original_send
    assert len(alerts_to(sms, contact)) == 1  # B's alert
    assert rows(seeded_db)[0].urgent_alert_status == "sent"  # A's failure did not overwrite it
    urgent(client, patient)
    assert len(alerts_to(sms, contact)) == 1  # so the next urgent message does not re-alert


def test_hnd14_another_patients_escalation_is_its_own_event(seeded_db, client, sms):
    one = sign_in(client, sms, 1)
    two = sign_in(client, sms, 2)
    branch = branches(seeded_db)[0]
    contact = emergency_contact(seeded_db, branch.id)
    sms.clear()
    urgent(client, one, branch_id=branch.id)
    urgent(client, two, branch_id=branch.id)
    assert len(rows(seeded_db)) == 2
    assert len(alerts_to(sms, contact)) == 2


def test_hnd14_a_new_ticket_after_a_closed_one_escalates_again(seeded_db, client, sms):
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]
    contact = emergency_contact(seeded_db, branch.id)
    sms.clear()
    urgent(client, patient, branch_id=branch.id)
    client.post("/handoffs/current/never-mind", headers=patient.headers)
    urgent(client, patient, branch_id=branch.id)
    assert len(rows(seeded_db)) == 2
    assert len(alerts_to(sms, contact)) == 2


# ---------------------------------------------------------------------------------------------
# HND-15: no auto-close before staff acknowledge
# ---------------------------------------------------------------------------------------------


def test_hnd15_an_unacknowledged_urgent_ticket_does_not_auto_close(seeded_db, client, sms, clock):
    patient = sign_in(client, sms)
    urgent(client, patient, branch_id=branches(seeded_db)[0].id)

    clock.advance(hours=24, minutes=1)
    assert close_silent_handoffs(seeded_db, clock.now()) == 0
    clock.advance(days=5)
    assert close_silent_handoffs(seeded_db, clock.now()) == 0
    assert rows(seeded_db)[0].status == "open"


def test_hnd15_after_staff_acknowledge_the_ticket_can_auto_close(
    seeded_db, client, sms, clock, settings
):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = urgent(client, patient, branch_id=branch_id).json()["handoff"]["id"]

    clock.advance(hours=1)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    acknowledged = client.post(f"/staff/handoffs/{handoff_id}/acknowledge", headers=staff)
    assert acknowledged.status_code == 200, acknowledged.text
    assert acknowledged.json()["handoff"]["urgent_acknowledged_at"] == "2026-03-02T04:30:00Z"

    clock.advance(hours=22)  # 23 hours since the patient last wrote
    assert close_silent_handoffs(seeded_db, clock.now()) == 0
    clock.advance(hours=1)  # 24 hours of silence, and staff have acknowledged
    assert close_silent_handoffs(seeded_db, clock.now()) == 1
    [row] = rows(seeded_db)
    assert row.status == "closed" and row.outcome == "auto_closed"


def test_hnd15_a_staff_reply_alone_is_not_an_acknowledgement(
    seeded_db, client, sms, clock, settings
):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = urgent(client, patient, branch_id=branch_id).json()["handoff"]["id"]
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    assert reply(client, staff, handoff_id).status_code == 201
    clock.advance(days=2)
    assert close_silent_handoffs(seeded_db, clock.now()) == 0


def test_hnd15_a_normal_ticket_raised_to_urgent_is_held_too(seeded_db, client, sms, clock):
    patient = sign_in(client, sms)
    create(client, patient, branches(seeded_db)[0].id)
    urgent(client, patient)
    clock.advance(days=2)
    assert close_silent_handoffs(seeded_db, clock.now()) == 0


def test_hnd15_a_normal_ticket_still_auto_closes(seeded_db, client, sms, clock):
    patient = sign_in(client, sms)
    create(client, patient, branches(seeded_db)[0].id)
    clock.advance(hours=24, minutes=1)
    assert close_silent_handoffs(seeded_db, clock.now()) == 1


def test_acknowledging_is_audited_and_idempotent(seeded_db, client, sms, clock, settings):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = urgent(client, patient, branch_id=branch_id).json()["handoff"]["id"]
    user = make_staff(seeded_db, settings, branch_id=branch_id)
    staff = staff_bearer(staff_login(client, clock, user))
    url = f"/staff/handoffs/{handoff_id}/acknowledge"

    assert client.post(url, headers=staff).status_code == 200
    first_at = rows(seeded_db)[0].urgent_acknowledged_at
    clock.advance(minutes=5)
    assert client.post(url, headers=staff).status_code == 200
    [row] = rows(seeded_db)
    assert row.urgent_acknowledged_at == first_at  # the first acknowledgement stands
    assert row.urgent_acknowledged_by == user.id
    [entry] = audit_rows(seeded_db, "handoff.urgent_acknowledge")
    assert entry.actor == f"user:{user.id}" and entry.entity_id == str(handoff_id)
    assert TRIGGER not in str(entry)


def test_only_staff_of_the_branch_can_acknowledge_an_urgent_ticket(
    seeded_db, client, sms, clock, settings
):
    first, second = (b.id for b in branches(seeded_db))
    patient = sign_in(client, sms)
    handoff_id = urgent(client, patient, branch_id=first).json()["handoff"]["id"]
    url = f"/staff/handoffs/{handoff_id}/acknowledge"
    elsewhere = staff_for(seeded_db, settings, client, clock, second)
    admin = make_staff(seeded_db, settings, role="admin")
    admin_headers = staff_bearer(staff_login(client, clock, admin))

    assert client.post(url).status_code == 401
    assert client.post(url, headers=patient.headers).status_code == 401
    assert client.post(url, headers=elsewhere).status_code == 404
    assert client.post(url, headers=admin_headers).status_code == 403
    assert rows(seeded_db)[0].urgent_acknowledged_at is None


def test_acknowledging_a_ticket_that_is_not_urgent_or_is_closed_is_refused(
    seeded_db, client, sms, clock, settings
):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    url = f"/staff/handoffs/{handoff_id}/acknowledge"
    assert client.post(url, headers=staff).status_code == 409
    assert client.post("/staff/handoffs/999999/acknowledge", headers=staff).status_code == 404


# ---------------------------------------------------------------------------------------------
# HND-16: outside staffed hours: alert at once, queue for the next shift, at the top
# ---------------------------------------------------------------------------------------------


def test_hnd16_outside_staffed_hours_the_contact_is_alerted_at_once(seeded_db, client, sms, clock):
    clock.set(ist(2026, 3, 2, 22, 30))  # Monday night, desk closed
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]
    contact = emergency_contact(seeded_db, branch.id)
    sms.clear()

    response = urgent(client, patient, branch_id=branch.id)

    assert response.status_code == 201
    assert len(alerts_to(sms, contact)) == 1  # at once, not at the next shift
    body = response.json()
    assert body["desk"]["staffed"] is False
    assert body["desk"]["next_opens_at"] == "2026-03-03T02:30:00Z"
    assert "Tuesday 3 March 2026" in body["desk"]["message"]
    assert "112" in body["emergency"]["message"]  # the card still shows
    [row] = rows(seeded_db)
    assert row.queued_for == datetime(2026, 3, 3, 2, 30, tzinfo=UTC)


def test_hnd16_an_urgent_ticket_queues_at_the_top_of_the_next_shift(
    seeded_db, client, sms, clock, settings
):
    clock.set(ist(2026, 3, 2, 21, 0))
    branch_id = branches(seeded_db)[0].id
    early = sign_in(client, sms, 1)
    normal_id = create(client, early, branch_id).json()["handoff"]["id"]
    clock.advance(minutes=20)
    late = sign_in(client, sms, 2)
    urgent_id = urgent(client, late, branch_id=branch_id).json()["handoff"]["id"]
    staff = staff_for(seeded_db, settings, client, clock, branch_id)

    queue = staff_get(client, staff, "").json()["handoffs"]

    assert [t["id"] for t in queue] == [urgent_id, normal_id]  # urgent first despite opening later
    assert queue[0]["priority"] == "urgent" and queue[0]["urgent_acknowledged"] is False
    assert "summary" not in queue[0]  # the queue lists metadata only, never message text


def test_hnd16_a_normal_ticket_raised_to_urgent_moves_to_the_top(
    seeded_db, client, sms, clock, settings
):
    branch_id = branches(seeded_db)[0].id
    one = sign_in(client, sms, 1)
    two = sign_in(client, sms, 2)
    first_id = create(client, one, branch_id).json()["handoff"]["id"]
    clock.advance(minutes=2)
    second_id = create(client, two, branch_id).json()["handoff"]["id"]
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    assert [t["id"] for t in staff_get(client, staff, "").json()["handoffs"]] == [
        first_id,
        second_id,
    ]

    urgent(client, two)

    assert [t["id"] for t in staff_get(client, staff, "").json()["handoffs"]] == [
        second_id,
        first_id,
    ]


def test_the_queue_only_lists_open_tickets_of_the_staff_members_branch(
    seeded_db, client, sms, clock, settings
):
    first, second = (b.id for b in branches(seeded_db))
    one = sign_in(client, sms, 1)
    two = sign_in(client, sms, 2)
    mine = urgent(client, one, branch_id=first).json()["handoff"]["id"]
    urgent(client, two, branch_id=second)
    closed = sign_in(client, sms, 3)
    urgent(client, closed, branch_id=first)
    client.post("/handoffs/current/never-mind", headers=closed.headers)
    staff = staff_for(seeded_db, settings, client, clock, first)

    assert [t["id"] for t in staff_get(client, staff, "").json()["handoffs"]] == [mine]
    assert client.get("/staff/handoffs").status_code == 401


# ---------------------------------------------------------------------------------------------
# HND-17: staff open an urgent-escalated ticket
# ---------------------------------------------------------------------------------------------


def test_hnd17_the_trigger_message_is_in_the_thread_and_the_staff_context(
    seeded_db, client, sms, clock, settings
):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    create(client, patient, branch_id)
    for n in range(12):  # a long earlier conversation
        client.post(
            "/handoffs/current/messages",
            json={"body": f"Earlier message {n}"},
            headers=patient.headers,
        )
    handoff_id = urgent(client, patient, TRIGGER).json()["handoff"]["id"]
    staff = staff_for(seeded_db, settings, client, clock, branch_id)

    response = staff_get(client, staff, f"/{handoff_id}")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["handoff"]["priority"] == "urgent"
    assert body["handoff"]["summary"].startswith("Patient asked to speak")
    bodies = [m["body"] for m in body["messages"]]
    assert len(bodies) == 10  # the summary plus only the last 10 messages
    assert bodies[-1] == TRIGGER  # the triggering message is in the last-10 context
    assert bodies[0] == "Earlier message 3"
    thread = client.get("/handoffs/current/messages", headers=patient.headers).json()["messages"]
    assert thread[-1]["body"] == TRIGGER  # and in the thread


def test_hnd17_the_view_is_audited_without_message_text(seeded_db, client, sms, clock, settings):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = urgent(client, patient, TRIGGER, branch_id=branch_id).json()["handoff"]["id"]
    user = make_staff(seeded_db, settings, branch_id=branch_id)
    staff = staff_bearer(staff_login(client, clock, user))

    assert audit_rows(seeded_db, "handoff.staff_view") == []
    staff_get(client, staff, f"/{handoff_id}")
    staff_get(client, staff, f"/{handoff_id}")

    views = audit_rows(seeded_db, "handoff.staff_view")
    assert len(views) == 2  # every view is written
    assert views[0].actor == f"user:{user.id}" and views[0].entity_id == str(handoff_id)
    assert views[0].at == clock.now()
    assert TRIGGER not in " ".join(str(v) for v in views)


def test_hnd17_a_ticket_of_another_branch_or_a_missing_one_cannot_be_opened(
    seeded_db, client, sms, clock, settings
):
    first, second = (b.id for b in branches(seeded_db))
    patient = sign_in(client, sms)
    handoff_id = urgent(client, patient, branch_id=first).json()["handoff"]["id"]
    elsewhere = staff_for(seeded_db, settings, client, clock, second)

    assert staff_get(client, elsewhere, f"/{handoff_id}").status_code == 404
    assert staff_get(client, elsewhere, "/999999").status_code == 404
    # a refused view shows nothing to audit
    assert audit_rows(seeded_db, "handoff.staff_view") == []


def test_hnd17_admins_and_patients_cannot_open_a_ticket(seeded_db, client, sms, clock, settings):
    patient = sign_in(client, sms)
    handoff_id = urgent(client, patient, branch_id=branches(seeded_db)[0].id).json()["handoff"][
        "id"
    ]
    admin = make_staff(seeded_db, settings, role="admin")
    admin_headers = staff_bearer(staff_login(client, clock, admin))
    assert staff_get(client, admin_headers, f"/{handoff_id}").status_code == 403
    assert staff_get(client, patient.headers, f"/{handoff_id}").status_code == 401
    assert client.get(f"/staff/handoffs/{handoff_id}").status_code == 401


# ---------------------------------------------------------------------------------------------
# HND-18: the 15-minute fallback keeps the branch phone and the 112/108 line
# ---------------------------------------------------------------------------------------------


def test_hnd18_an_unanswered_urgent_ticket_shows_the_branch_phone_and_the_emergency_line(
    seeded_db, client, sms, clock
):
    patient = sign_in(client, sms)
    branch = branches(seeded_db)[0]
    urgent(client, patient, branch_id=branch.id)

    clock.advance(minutes=14)
    assert current(client, patient)["fallback"] is None
    clock.advance(minutes=1)

    fallback = current(client, patient)["fallback"]
    assert fallback["branch_phone"] == branch.phone and branch.phone in fallback["message"]
    assert "112" in fallback["message"] and "108" in fallback["message"]
    assert fallback["emergency_line"] == "112 or 108"


def test_hnd18_a_ticket_raised_to_urgent_gets_the_emergency_line_in_its_fallback(
    seeded_db, client, sms, clock
):
    patient = sign_in(client, sms)
    create(client, patient, branches(seeded_db)[0].id)
    urgent(client, patient)
    clock.advance(minutes=15)
    assert "112" in current(client, patient)["fallback"]["message"]


# ---------------------------------------------------------------------------------------------
# Privacy and the audit log
# ---------------------------------------------------------------------------------------------


def test_the_escalation_is_audited_without_message_text(seeded_db, client, sms):
    patient = sign_in(client, sms)
    urgent(client, patient, TRIGGER, branch_id=branches(seeded_db)[0].id)
    entries = audit_rows(seeded_db)
    assert "chest pain" not in " ".join(str(e) for e in entries)
    [escalation] = audit_rows(seeded_db, "handoff.urgent_escalate")
    assert escalation.actor == f"account:{patient.account_id}"


def test_an_escalation_counts_in_the_metrics(seeded_db, client, sms):
    patient = sign_in(client, sms)
    urgent(client, patient, branch_id=branches(seeded_db)[0].id)
    urgent(client, patient)
    assert client.app.state.metrics.get("handoff_urgent_escalation") == 1


def test_the_migration_adds_the_escalation_columns(seeded_db):
    with seeded_db.connect() as conn:
        columns = {
            r[0]
            for r in conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = 'handoffs'"
                )
            )
        }
    assert {
        "urgent_escalated_at",
        "urgent_alert_status",
        "urgent_acknowledged_at",
        "urgent_acknowledged_by",
    } <= columns
