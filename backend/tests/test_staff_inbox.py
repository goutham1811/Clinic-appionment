"""Staff inbox and ticket-scoped conversation view (plan sections 8.6, 9.7 and 12; STF-13 to
STF-16 and the API side of UI-10).

Staff see the handoff summary plus the last 10 messages, in the ticket only. There is no
transcript search or browsing, every ticket view is audited, and admins have no transcript
access (D33). Phones, summaries and messages are invented.
"""

from datetime import timedelta

import pytest
from sqlalchemy import text

from app.main import create_app
from tests.staff_helpers import audit_rows, make_staff
from tests.staff_helpers import bearer as staff_bearer
from tests.staff_helpers import login as staff_login
from tests.test_handoffs import branches, create, rows, sign_in, staff_for

SUMMARY = "Patient asked for a refund of the consultation fee."
LAST_TEN = 10


def thread(db, settings, handoff_id: int, count: int) -> list[str]:
    """Fill a ticket's thread with ``count`` alternating patient and staff messages, oldest
    first, and return their bodies."""
    with db.connect() as conn:
        ticket = conn.execute(
            text("SELECT branch_id, opened_at FROM handoffs WHERE id = :i"), {"i": handoff_id}
        ).one()
    author = make_staff(db, settings, branch_id=ticket.branch_id)
    bodies = []
    with db.begin() as conn:
        for n in range(1, count + 1):
            sender = "patient" if n % 2 else "staff"
            body = f"Message number {n:02d} of the thread."
            conn.execute(
                text(
                    "INSERT INTO handoff_messages (handoff_id, sender, staff_user_id, body, "
                    "created_at) VALUES (:h, :s, :u, :b, :at)"
                ),
                {
                    "h": handoff_id,
                    "s": sender,
                    "u": author.id if sender == "staff" else None,
                    "b": body,
                    "at": ticket.opened_at + timedelta(minutes=n),
                },
            )
            bodies.append(body)
    return bodies


def open_ticket(client, db, sms, n: int = 1, branch_index: int = 0, **overrides) -> tuple[int, int]:
    """A patient opens a ticket; returns (ticket id, branch id)."""
    branch_id = branches(db)[branch_index].id
    patient = sign_in(client, sms, n)
    overrides.setdefault("summary", SUMMARY)
    handoff_id = create(client, patient, branch_id, **overrides).json()["handoff"]["id"]
    return handoff_id, branch_id


def view(client, headers: dict, handoff_id: int):
    return client.get(f"/staff/handoffs/{handoff_id}", headers=headers)


# ---------------------------------------------------------------------------------------------
# STF-13 and UI-10: the summary plus the last 10 messages
# ---------------------------------------------------------------------------------------------


def test_stf13_a_ticket_with_15_messages_shows_the_summary_and_only_the_last_10(
    seeded_db, client, sms, clock, settings
):
    handoff_id, branch_id = open_ticket(client, seeded_db, sms)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    bodies = thread(seeded_db, settings, handoff_id, 15)

    response = view(client, staff, handoff_id)

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["handoff"]["summary"] == SUMMARY
    assert data["handoff"]["id"] == handoff_id
    assert [m["body"] for m in data["messages"]] == bodies[-LAST_TEN:]  # oldest first
    assert bodies[0] not in response.text and bodies[4] not in response.text
    assert {m["sender"] for m in data["messages"]} == {"patient", "staff"}


def test_stf13_a_short_thread_is_shown_whole(seeded_db, client, sms, clock, settings):
    handoff_id, branch_id = open_ticket(client, seeded_db, sms)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    bodies = thread(seeded_db, settings, handoff_id, 3)

    data = view(client, staff, handoff_id).json()

    assert [m["body"] for m in data["messages"]] == bodies


def test_stf13_a_ticket_with_no_messages_shows_the_summary_alone(
    seeded_db, client, sms, clock, settings
):
    handoff_id, branch_id = open_ticket(client, seeded_db, sms)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)

    data = view(client, staff, handoff_id).json()

    assert data["handoff"]["summary"] == SUMMARY
    assert data["messages"] == []


def test_stf13_a_patient_message_reaches_the_view_and_pushes_out_the_oldest(
    seeded_db, client, sms, clock, settings
):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id, summary=SUMMARY).json()["handoff"]["id"]
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    bodies = thread(seeded_db, settings, handoff_id, LAST_TEN)
    client.post("/handoffs/current/messages", json={"body": "Any news?"}, headers=patient.headers)

    shown = [m["body"] for m in view(client, staff, handoff_id).json()["messages"]]

    assert shown == bodies[1:] + ["Any news?"]


def test_ui10_the_view_carries_a_summary_and_messages_and_nothing_to_search_with(
    seeded_db, client, sms, clock, settings
):
    handoff_id, branch_id = open_ticket(client, seeded_db, sms)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    thread(seeded_db, settings, handoff_id, 15)

    data = view(client, staff, handoff_id).json()

    assert set(data) == {"handoff", "messages"}
    assert len(data["messages"]) == LAST_TEN
    # Query parameters cannot widen the view or filter it: there is no search and no paging.
    widened = client.get(
        f"/staff/handoffs/{handoff_id}?limit=100&offset=0&q=Message&before=1&all=true",
        headers=staff,
    ).json()
    assert widened == data


# ---------------------------------------------------------------------------------------------
# STF-14: no transcript search or browsing
# ---------------------------------------------------------------------------------------------


def staff_and_admin_routes(app) -> list[tuple[str, str]]:
    """Every method and path the app serves under the staff, admin and privacy prefixes, read
    from the OpenAPI schema so it covers whatever the routers include."""
    return sorted(
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        if path.startswith(("/staff", "/admin", "/privacy"))
        for method in operations
    )


def test_stf14_no_route_searches_or_browses_transcripts(settings, db, redis_client, clock, sms):
    app = create_app(settings, clock, sms)
    try:
        routes = staff_and_admin_routes(app)
    finally:
        app.state.engine.dispose()
        app.state.redis.close()
    assert routes  # the check looks at something

    for method, path in routes:
        lowered = path.lower()
        for word in ("transcript", "search", "messages", "conversation", "chat"):
            assert word not in lowered, (method, path)

    # The only way to a handoff's messages is the one ticket: staff open it by its id.
    reads = [path for method, path in routes if method == "GET" and "handoffs" in path]
    assert reads == ["/staff/handoffs", "/staff/handoffs/{handoff_id}"]


@pytest.mark.parametrize(
    "path",
    [
        "/staff/transcripts",
        "/staff/transcripts/search",
        "/staff/handoffs/search",
        "/staff/handoffs/{id}/messages",
        "/staff/handoffs/{id}/transcript",
        "/staff/messages",
        "/staff/conversations",
        "/admin/transcripts",
        "/admin/handoffs/{id}",
        "/admin/handoffs/{id}/messages",
    ],
)
def test_stf14_the_transcript_paths_an_attacker_would_guess_do_not_exist(
    seeded_db, client, sms, clock, settings, path
):
    handoff_id, branch_id = open_ticket(client, seeded_db, sms)
    thread(seeded_db, settings, handoff_id, 15)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    admin = staff_bearer(staff_login(client, clock, make_staff(seeded_db, settings, role="admin")))

    for headers in (staff, admin):
        response = client.get(path.format(id=handoff_id) + "?q=Message", headers=headers)
        # 422: "search" read as a ticket id is not a number, so nothing is looked up.
        assert response.status_code in (403, 404, 405, 422), (path, response.status_code)
        assert "Message number" not in response.text


def test_stf14_the_inbox_list_names_tickets_but_carries_no_text(
    seeded_db, client, sms, clock, settings
):
    handoff_id, branch_id = open_ticket(client, seeded_db, sms)
    thread(seeded_db, settings, handoff_id, 15)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)

    response = client.get("/staff/handoffs?q=Message", headers=staff)

    assert response.status_code == 200
    assert "Message number" not in response.text and SUMMARY not in response.text
    [ticket] = response.json()["handoffs"]
    assert ticket["id"] == handoff_id
    assert "summary" not in ticket and "messages" not in ticket


# ---------------------------------------------------------------------------------------------
# STF-15: every ticket view is audited
# ---------------------------------------------------------------------------------------------


def test_stf15_a_ticket_view_is_written_to_the_audit_log(seeded_db, client, sms, clock, settings):
    handoff_id, branch_id = open_ticket(client, seeded_db, sms)
    user = make_staff(seeded_db, settings, branch_id=branch_id)
    staff = staff_bearer(staff_login(client, clock, user))
    thread(seeded_db, settings, handoff_id, 15)
    assert audit_rows(seeded_db, "handoff.staff_view") == []

    assert view(client, staff, handoff_id).status_code == 200

    [entry] = audit_rows(seeded_db, "handoff.staff_view")
    assert entry.actor == f"user:{user.id}"
    assert entry.entity == "handoff" and entry.entity_id == str(handoff_id)
    assert entry.at == clock.now()
    assert entry.after == {"messages_shown": LAST_TEN}


def test_stf15_each_view_is_its_own_entry(seeded_db, client, sms, clock, settings):
    handoff_id, branch_id = open_ticket(client, seeded_db, sms)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)

    for _ in range(3):
        view(client, staff, handoff_id)

    assert len(audit_rows(seeded_db, "handoff.staff_view")) == 3


def test_stf15_the_audit_entry_holds_no_message_or_summary_text(
    seeded_db, client, sms, clock, settings
):
    handoff_id, branch_id = open_ticket(client, seeded_db, sms)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    thread(seeded_db, settings, handoff_id, 15)
    view(client, staff, handoff_id)

    everything = " ".join(str(r) for r in audit_rows(seeded_db, "handoff.staff_view"))

    assert "Message number" not in everything and "refund" not in everything


def test_stf15_the_inbox_list_is_not_a_ticket_view(seeded_db, client, sms, clock, settings):
    _, branch_id = open_ticket(client, seeded_db, sms)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)

    client.get("/staff/handoffs", headers=staff)

    assert audit_rows(seeded_db, "handoff.staff_view") == []


def test_a_refused_view_is_not_audited_as_a_view(seeded_db, client, sms, clock, settings):
    handoff_id, _ = open_ticket(client, seeded_db, sms)
    other_branch = branches(seeded_db)[1].id
    elsewhere = staff_for(seeded_db, settings, client, clock, other_branch)

    assert view(client, elsewhere, handoff_id).status_code == 404

    assert audit_rows(seeded_db, "handoff.staff_view") == []


# ---------------------------------------------------------------------------------------------
# STF-16: admins have no transcript access
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["admin", "privacy_officer"])
def test_stf16_an_admin_cannot_open_a_ticket_or_the_inbox(
    seeded_db, client, sms, clock, settings, role
):
    handoff_id, _ = open_ticket(client, seeded_db, sms)
    thread(seeded_db, settings, handoff_id, 15)
    headers = staff_bearer(staff_login(client, clock, make_staff(seeded_db, settings, role=role)))

    for path in (f"/staff/handoffs/{handoff_id}", "/staff/handoffs"):
        response = client.get(path, headers=headers)
        assert response.status_code == 403, (path, response.text)
        assert "Message number" not in response.text and SUMMARY not in response.text

    assert audit_rows(seeded_db, "handoff.staff_view") == []


def test_stf16_visitors_and_patients_cannot_open_a_ticket(seeded_db, client, sms):
    handoff_id, _ = open_ticket(client, seeded_db, sms)
    patient = sign_in(client, sms)

    for path in (f"/staff/handoffs/{handoff_id}", "/staff/handoffs"):
        assert client.get(path).status_code == 401
        assert client.get(path, headers={"Authorization": "Bearer nope"}).status_code == 401
        assert client.get(path, headers=patient.headers).status_code == 401


# ---------------------------------------------------------------------------------------------
# Branch scope
# ---------------------------------------------------------------------------------------------


def test_staff_cannot_open_a_ticket_of_another_branch(seeded_db, client, sms, clock, settings):
    handoff_id, _ = open_ticket(client, seeded_db, sms)
    thread(seeded_db, settings, handoff_id, 5)
    elsewhere = staff_for(seeded_db, settings, client, clock, branches(seeded_db)[1].id)

    response = view(client, elsewhere, handoff_id)

    assert response.status_code == 404  # the same answer as a ticket that does not exist
    assert "Message number" not in response.text and SUMMARY not in response.text
    assert view(client, elsewhere, 424242).json() == response.json()


# ---------------------------------------------------------------------------------------------
# The inbox: own branch, open tickets, urgent first
# ---------------------------------------------------------------------------------------------


def test_the_inbox_lists_the_open_tickets_of_the_staff_members_branch_only(
    seeded_db, client, sms, clock, settings
):
    mine, branch_id = open_ticket(client, seeded_db, sms, n=1)
    open_ticket(client, seeded_db, sms, n=2, branch_index=1)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)

    listed = client.get("/staff/handoffs", headers=staff).json()["handoffs"]

    assert [t["id"] for t in listed] == [mine]
    assert listed[0]["status"] == "open" and listed[0]["branch_id"] == branch_id


def test_the_inbox_leaves_out_closed_tickets(seeded_db, client, sms, clock, settings):
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    create(client, patient, branch_id)
    client.post("/handoffs/current/never-mind", headers=patient.headers)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)

    assert client.get("/staff/handoffs", headers=staff).json()["handoffs"] == []


def test_staff_can_view_a_closed_ticket_of_their_own_branch(
    seeded_db, client, sms, clock, settings
):
    # Decided by the captain (#76): closed tickets of the own branch stay viewable, and audited.
    patient = sign_in(client, sms)
    branch_id = branches(seeded_db)[0].id
    handoff_id = create(client, patient, branch_id).json()["handoff"]["id"]
    client.post("/handoffs/current/never-mind", headers=patient.headers)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)

    assert view(client, staff, handoff_id).status_code == 200
    assert len(audit_rows(seeded_db, "handoff.staff_view")) == 1


def test_the_inbox_puts_urgent_first_then_the_oldest(seeded_db, client, sms, clock, settings):
    branch_id = branches(seeded_db)[0].id
    first, _ = open_ticket(client, seeded_db, sms, n=1)
    clock.advance(minutes=5)
    second, _ = open_ticket(client, seeded_db, sms, n=2)
    clock.advance(minutes=5)
    urgent, _ = open_ticket(client, seeded_db, sms, n=3, priority="urgent", reason_code="urgent")
    staff = staff_for(seeded_db, settings, client, clock, branch_id)

    listed = client.get("/staff/handoffs", headers=staff).json()["handoffs"]

    assert [t["id"] for t in listed] == [urgent, first, second]
    assert [t["priority"] for t in listed] == ["urgent", "normal", "normal"]


def test_equally_urgent_tickets_show_when_they_were_opened_and_why(
    seeded_db, client, sms, clock, settings
):
    first, branch_id = open_ticket(client, seeded_db, sms, n=1)
    clock.advance(minutes=1)
    second, _ = open_ticket(client, seeded_db, sms, n=2)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)

    listed = client.get("/staff/handoffs", headers=staff).json()["handoffs"]

    assert [t["id"] for t in listed] == [first, second]
    assert {"opened_at", "queued_for", "first_response_at", "reason_code"} <= set(listed[0])


def test_viewing_a_ticket_changes_nothing_about_it(seeded_db, client, sms, clock, settings):
    handoff_id, branch_id = open_ticket(client, seeded_db, sms)
    staff = staff_for(seeded_db, settings, client, clock, branch_id)
    before = rows(seeded_db)

    view(client, staff, handoff_id)

    assert rows(seeded_db) == before  # no first response, no status change
