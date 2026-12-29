# Staff inbox and ticket view

Plan sections 8.6, 9.7 and 12 (D33). Tests: `backend/tests/test_staff_inbox.py` (STF-13 to STF-16,
and the API side of UI-10).

The ticket and inbox routes need a front-desk (`staff`) session and only reach tickets of the staff member's own
branch. Admins, the privacy officer, patients and visitors are refused (`403` or `401`).

## Inbox

`GET /staff/handoffs` lists the open tickets of the caller's branch: urgent first, then the oldest
opened. Each entry has the ticket id, status, priority, reason code, source agent, and the opened,
queued and first-response times. It carries no summary and no message text.

## One ticket

`GET /staff/handoffs/{id}` returns `{"handoff": {..., "summary"}, "messages": [...]}`: the summary
and the last 10 messages, oldest first. A ticket of another branch, or one that does not exist,
returns the same `404`.

- Query parameters (`limit`, `q`, `before` and so on) are ignored. There is no way to ask for
  more than the last 10, and no search.
- Every view writes `handoff.staff_view` to the audit log in the same transaction as the read:
  the staff user, the ticket id and how many messages were shown. Never any text. Listing the
  inbox is not a view and is not audited. A refused view is not audited as a view.
- Viewing changes nothing on the ticket.

## Urgent escalation

Plan D52. Tests: `backend/tests/test_urgent_escalation.py` (HND-13 to HND-18). An urgent message
raises the patient's one open ticket in place (or opens it), adds the triggering message to the
thread so staff see it, and sends one alert to the branch emergency contact whatever the desk
hours. Repeat urgent messages only add to the thread. The alert is at-least-once (see `README.md`).

- `POST /handoffs/urgent` (verified patient; the pre-screen's host call, in no agent's tool list)
  takes `{message, branch_id?}`; `POST /handoffs` with `priority: urgent` escalates the same way.
- `POST /staff/handoffs/{id}/acknowledge` (front-desk, own branch) records the acknowledgement.
  `404` for another branch, `409 handoff_closed`, `409 not_urgent`.
- An urgent ticket is not auto-closed before it is acknowledged.

## What does not exist

No transcript search, no message list for a ticket, no browsing by patient, and no admin route to
a ticket. A test reads the OpenAPI schema and fails if a staff, admin or privacy path mentions
transcripts, search or messages. Replying to a ticket (`POST /staff/handoffs/{id}/reply`) is in
`docs/plan.md` section 8.6 and `backend/tests/test_handoffs.py`.

The staff portal has an Inbox tab (`frontend/src/Inbox.jsx`), which the unified app (`/app.html`,
issue #217) also shows at `#/staff/inbox`. The list shows ticket id, priority,
reason and opened time only. Opening a ticket calls `GET /staff/handoffs/{id}` (the audited view)
and shows the summary plus the last 10 messages, with no search box. Times are shown in branch time
with the full date. In the unified app the top bar shows the number of open tickets, from the same list
and with a link to the Inbox (issue #233, see `docs/staff-auth.md`), and the Patient Management screen links to it too (issue #238). The Playwright check for UI-10 is `frontend/e2e/staff-inbox.spec.js` (backend
stubbed).
