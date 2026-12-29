# Accounts, dependents and walk-in profiles

Plan sections 6, 9.7 and 12 (D3, D10, D15, D23, D30). Rules live in `backend/app/profiles.py` and
`backend/app/staff_accounts.py`; tests are `backend/tests/test_accounts.py` (ACC-01 to ACC-12).

## Patient side

- One phone owns one account; a phone is unique per account. Logging in by OTP with a known
  number reuses the account.
- `GET /profiles`, `GET /profiles/{id}` and `POST /profiles` use the verified session's account.
  A profile that is missing and one that belongs to someone else both answer `404`.
- A profile is shown as a label such as `Profile 1 (child)`. Names are never returned, so a
  caller that feeds the model gets labels only.
- The server decides whether a profile is a minor from the date of birth (under 18, clinic time), and re-derives it on every read, so a profile stops being a minor on the 18th birthday.
  The client cannot send `is_minor` or a consent time. A minor needs `guardian_consent: true`, is
  stored with the consent time, and can never be the account's own (`self`) profile. Anonymous
  and unverified accounts cannot add profiles.
- `GET /appointments` lists the account's own appointments, past and cancelled ones included: doctor,
  service, branch, status, and the date and time in the branch's timezone. `can_change` says whether
  it is confirmed and has not started; the change itself is still checked against the policies. It
  returns no patient name and no profile. A signed-in staff member or admin gets `403`, no session
  `401`. The unified app's My Appointments screen shows it, and reschedules and cancels through the
  existing routes: a change is requested first and made only by Confirm. A time held in the chat can
  be confirmed or released there too.
- `GET /appointments/{id}` shows an own appointment (doctor, date, time). Someone else's is `404`.
- `PUT /account/phone` always answers `403`: a patient or the chat never changes a number.

## Front desk (role `staff`; admins are refused)

- Walk-in: `POST /staff/walk-ins/read-back` texts a code to the number; the person reads it out
  and staff send it with `POST /staff/walk-ins`. The code is six digits and needs a phone; anything
  else is a `422`. A code belongs to the staff member who asked, works
  once, expires after the OTP lifetime, and locks after the OTP attempt limit. Without a phone the
  profile is staff-only: no phone, not verified. A wrong code creates nothing. A minor is never a
  walk-in; they are added as a dependent under a guardian's verified account.
- Merge: the walk-in account is `verified = false` and holds the verified phone. The person's first
  OTP login with that number finds the account, marks it verified and everything on it, appointments
  included, is theirs (audited as `account.walk_in_claimed`).
- Phone change: `POST /staff/accounts/{id}/phone` needs `in_person_check: true`, moves the number,
  signs out the account's sessions and writes `account.phone_changed` to the audit log with only the
  last four digits of each number. No screen offers it: the Patient Management screen
  (`docs/staff-scheduling.md`) leaves it out on purpose.
- Read-back codes are stored as keyed hashes in `phone_read_backs` and deleted with the OTP request
  log (class `otp_request_log`).
