# Privacy, retention and deletion

Plan sections 8.7 and 12 (D35, D54). Rules live in `backend/app/privacy.py` and
`backend/app/jobs/retention.py`; tests are `backend/tests/test_privacy.py` (PRV-01 to 03, 05 to
08, 12 to 16) and `test_retention.py` (PRV-04).

- **Retention:** every class in the `retention` table has a purger. Change `keep_days` and the next
  run follows it; no code change. `memory_fact` is NULL (kept until the patient deletes it).
- **Waitlist:** an entry is kept 30 days after its window ends, then removed (class
  `expired_waitlist_entry`, D58). Entries inside their window are never touched. The row comes from `app/defaults.py` (installed by
  migration 0001 on fresh databases); an already-migrated database gets it only when the defaults
  install is re-run: call `install_defaults(conn)` from `app.defaults` inside an `engine.begin()`
  block (idempotent, `ON CONFLICT DO NOTHING`).
- **Chats:** `chat_messages` holds the transcript (90 days). `outage_records` and
  `anonymous_urgent_counts` are content-free operational records (3 years).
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
