# Staff scheduling portal

Plan sections 9.7 and 9.9; D9, D36. Tests: `backend/tests/test_staff_schedule.py` (STF-01 to STF-07,
STF-21, STF-22), `backend/tests/test_dashboard.py` (dashboard counts),
`frontend/e2e/time-off-conflict.spec.js` (UI-08) and
`frontend/e2e/staff-portal.spec.js` (marking a visit completed).

Everything under `/staff` here needs a front-desk (`staff`) session and works inside that
account's one branch. A doctor or appointment of another branch returns the same `404` as a missing
one. Admins, patients and visitors are refused.

## What staff see

Ids, doctor and service names, times (UTC on the wire, with a full-date branch-time `label`),
status and `created_via`. Never a patient name, phone, date of birth or chat text. The walk-in form
sends a name once to create the profile and does not show it again.

## Routes

- `GET /staff/doctors`, `GET /staff/calendar?date_from&date_to[&doctor_id]` (at most 31 days).
- `GET|POST /staff/doctors/{id}/time-off`, `DELETE .../time-off/{tid}`.
- `PUT /staff/doctors/{id}/working-hours` (`{"hours":[{weekday,start_time,end_time}]}`) and
  `PUT /staff/doctors/{id}/shift` (`{"shift_id"}`; keeps the weekdays the doctor works now).
- `GET /staff/dashboard`: dashboard counts for the session's branch, no parameters. The same line an
  admin gets for that branch from `GET /admin/dashboard`; `backend/app/dashboard.py` defines each count.
  The staff dashboard in the unified app (`/app.html#/staff/dashboard`, issue #227) shows it.
- `GET /staff/appointments/{id}`, `POST .../cancel`, `POST .../move`, `POST .../no-show`,
  `POST .../completed`.
- `POST /staff/bookings`: a walk-in booking, stored with `created_via='portal'`, no hold step.
- `GET /admin/reports/appointments`: counts and rates by branch and overall, admin only.

## How a visit ended

`no-show` and `completed` take no body and follow the same rules: only a `confirmed` appointment that
has started, otherwise `409` (`not_confirmed` or `not_started`). A second press is therefore refused
and changes nothing, and neither action can be undone here. Each writes one audit row
(`appointment.no_show` or `appointment.completed`) with ids and statuses only. On the schedule,
"Mark completed" asks for a confirmation first; "No-show" does not.

The no-show rate in the reports is no-shows divided by completed plus no-shows, so it is only right
when staff record both.

## Conflicts (D9)

Time off, working-hours and shift changes are refused with `409 appointment_conflicts` and a
`conflicts` list while confirmed appointments would be stranded. Nothing is cancelled by the
refusal. Staff cancel or move the listed appointments (the patient gets an SMS if they consented)
and retry. Time off and working-hours or shift changes also expire live booking holds that fall
outside the new availability. Cancelling or moving an appointment expires any staged patient
reschedule or cancel on it, so a later Confirm cannot overwrite the staff change.

Edits write the rows the availability engine reads, so the next lookup shows them (STF-21).
Each change is audited with ids, times and statuses, never names or typed reasons. Admins can read the
schedule changes, not the appointment ones (see [admin-config.md](admin-config.md#reading-the-audit-log)).
