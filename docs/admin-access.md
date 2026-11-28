# Admin access and patient-record break-glass

Plan sections 3, 9.8 and 12 (D34). Tests: `backend/tests/test_admin_access.py` (STF-08, STF-10,
STF-11, STF-12).

## Who sees what

| Role | Patient-level data (profiles, appointments, transcripts) |
|---|---|
| Admin | Never. Configuration and aggregate reports only. |
| Front desk | Their own branch, through the staff routes for that work. |
| Privacy officer | Only through break-glass, with a reason. |
| Patients and visitors | Not on any staff or privacy route. |

There is no admin route that returns patient-level data, so an admin has nothing to ask for.
Every route under `/privacy/` is limited to `privacy_officer` by the role check, so an admin who
calls one gets `403` before anything is read.

## Break-glass: open a patient record

`POST /privacy/break-glass/profiles/{profile_id}` with `{"reason": "..."}`.

- The reason is required. A missing, empty or blank reason is refused with `422` and nothing is
  read or audited.
- It returns the profile, the account's phone number and the profile's appointments (times in
  the branch timezone, with the full date).
- Each call writes `privacy.break_glass_access` to the audit log in the same transaction as the
  read: the officer's user id, the profile id, the reason and what was opened. The entry never
  holds the patient's name or phone number. An unknown profile id returns `404` and is audited
  with `found: false`.
- The reason applies to one call. Each access needs its own.
- Put a ticket number or a plain sentence in the reason. No patient details.

Chat transcripts are not stored yet. When they are, the privacy officer's access to them is added
here, with the same reason and audit rules, and not as a search or browse endpoint (D33).

The related break-glass step that unlocks the last admin account is in `docs/staff-auth.md`.
