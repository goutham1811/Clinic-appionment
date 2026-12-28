# Privacy, retention and deletion

Plan sections 8.7 and 12 (D35, D54). Rules live in `backend/app/privacy.py` and
`backend/app/jobs/retention.py`; tests are `backend/tests/test_privacy.py` (PRV-01 to 03, 05 to
08, 12 to 16) and `test_retention.py` (PRV-04).

- **Retention:** every class in the `retention` table has a purger. An admin changes
  `keep_days` on the admin portal's Retention page (see
  [admin-config.md](admin-config.md#retention-periods)) and the next run follows it; no code change.
  `memory_fact` is NULL (kept until the patient deletes it), and the API refuses to give it a period.
  The default periods are in plan section 12.
- **Waitlist:** an entry is removed once its period after the window's end is over (class
  `expired_waitlist_entry`). Entries inside their window are never touched. Existing databases need
  the defaults re-installed to get the row; see plan D58.
- **Chats:** `chat_messages` holds the transcript (class `chat_transcript`). `outage_records` and
  `anonymous_urgent_counts` are content-free operational records (class `operational_record`).
- **Memory:** `GET /account/memory`, `DELETE /account/memory/{id}`, `DELETE /account/memory`.
  Another account's fact answers `404`.
- **Deletion:** `POST /account/deletion-request` deletes chats, memory, ticket text, waitlist rows,
  holds and sessions at once; closes open tickets (`patient_deleted`); strips dependent details;
  replaces name and phone with a token and sets `deleted_at`. Appointment rows and ticket metadata
  stay until their retention ends, then the retention job removes the empty account shell.
  Confirmed future appointments are kept and their reminders are cancelled (captain decision).
  For each one, the appointment's branch front desk gets a placeholder ticket in the staff inbox
  ("Deletion requested, handle manually"), with no name, phone or text. It stays open until the
  visit is over or the appointment is no longer confirmed. The patient's confirmation says that
  upcoming appointments remain and reminders are stopped.
- Audit entry `account.deletion_requested` holds no phone or text.

## Patient pages (#172)

`frontend/privacy.html`, code in `frontend/src/privacy/`, over the routes above (no new backend
route). One page, four hash addresses: `#/memory` (list, delete one, delete all), `#/delete` (what
is deleted now, what is kept and for how long, what happens next, then a checkbox and a second
button before anything is sent), `#/sms` (one switch, one request either way, PRV-11) and
`#/notice` (privacy notice and complaint contact, no sign-in). Sign-in is the chat's phone-code step
and the same server session; the token stays in memory.

- **Wording:** every legal text (notice, SMS consent, deletion explanation, complaint contact) is in
  one editable file, `frontend/src/legal-text.json`. It is DRAFT wording for the legal advisor's
  review under #23, and the pages say so. The chat's own notice is unchanged. The complaint contact
  is not decided: the file holds a marked placeholder the clinic must fill in.
- **Explanation text:** `app.privacy` exports `DELETED_NOW`, `KEPT_RECORDS` (no retention number, because an admin can change it) and `NEXT_STEPS`; the wording file's three lists must equal them (a test checks it), apart from the DRAFT tag.
- **Draft sentence:** "confirmed future appointments stay and their reminders stop" (and the front-desk next step) is the backend's current behaviour, recorded here as an owner decision but not in the plan's decision log; it is an open ruling for the legal advisor under #23, so it is marked DRAFT in the wording file.
- **Deletion page:** it says chats and memory are deleted now, name and phone become a token,
  appointment records are kept until retention ends, confirmed future appointments stay with
  reminders stopped, and the front desk is told so it can handle them manually. It states no
  deadline, because the plan sets none. After the request it shows the server's own confirmation
  (which says whether appointments remain) and signs the patient out.
- **Inside the unified app (#221):** `/app.html` shows the same page components as its Privacy screen
  (`frontend/src/app/PrivacyScreen.jsx`), at `#/privacy/memory`, `#/privacy/delete`, `#/privacy/sms`
  and `#/privacy/notice`. The rules and wording are the same; `/privacy.html` and its own addresses
  are unchanged. A visitor's Privacy entry opens the notice, with no sign-in, and the other pages ask
  for the phone code there. A patient's entry opens all four with the app's one sign-in. Staff see
  the notice only, and so does an admin, at `#/admin/notice` under Privacy Management. Sign-out and a
  role switch clear the screen. A deletion, or a session the server ended, signs the patient out of
  the whole app and clears the chat; the deletion confirmation stays up until the patient opens
  another page.
- **Tests:** `frontend/e2e/privacy.spec.js` (stubbed backend: PRV-08, PRV-10, PRV-11, ACC-02, the
  deletion flow, keyboard-only walks, axe scan at desktop and 375px width) and the scan in
  `a11y.spec.js`; `app-shell.spec.js` covers the pages inside the unified app; the data rules
  themselves are `backend/tests/test_privacy.py`, and
  `test_privacy_page_text.py` holds the page wording to them. A screen-reader pass and the clinic
  team's review are human steps still to do before launch.
