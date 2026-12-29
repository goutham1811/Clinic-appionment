# Staff scheduling portal

Plan sections 9.7 and 9.9; D9, D36. Tests: `backend/tests/test_staff_schedule.py` (STF-01 to STF-07,
STF-21, STF-22), `backend/tests/test_staff_appointments.py` (the Appointments list),
`backend/tests/test_dashboard.py` (dashboard counts),
`frontend/e2e/time-off-conflict.spec.js` (UI-08), `frontend/e2e/staff-portal.spec.js` (marking a
visit completed), `frontend/e2e/staff-appointments.spec.js` (the Appointments screen) and
`frontend/e2e/patient-management.spec.js` (the Patient Management screen).

Everything under `/staff` here needs a front-desk (`staff`) session and works inside that
account's one branch. A doctor or appointment of another branch returns the same `404` as a missing
one. Admins, patients and visitors are refused.

## What staff see

Ids, doctor and service names, times (UTC on the wire, with a full-date branch-time `label`),
status and `created_via`. Never a patient name, phone, date of birth or chat text. The walk-in form
sends a name once to create the profile and does not show it again.

## Routes

- `GET /staff/doctors`, `GET /staff/calendar?date_from&date_to[&doctor_id]` (at most 31 days).
- `GET /staff/appointments[?date_from&date_to&doctor_id&status]`: the branch's appointments with a
  fixed key set (ids, doctor, service, times, branch-local `date` and `label`, status). It takes no
  branch. Without dates it answers for the branch's today and the six days after it. One date
  without the other, more than 31 days, or an end before the start gets `422 invalid_range`. A day
  is the branch's local day, so a night-shift visit after midnight belongs to the new day.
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

## The Appointments screen

`/app.html#/staff/appointments` (issue #231) shows that list, or a month calendar with the same rows
listed below it. Doctor and status filter both; the date filter is on the list only, since the
calendar always asks for its whole month. A confirmed appointment can be marked completed
or no-show, moved or cancelled, through the routes above and each after a confirm step.
Confirming a booking stays the patient's action. After every action, refused or not, the screen reads
the list again from the backend.

## The Patient Management screen

`/app.html#/staff/patients` (issue #238) groups what the front desk can already do for a patient: the
walk-in booking form, the same component as on the Schedule screen but offering active doctors only,
and a link to the handoff inbox (`docs/staff-inbox.md`). It has no patient list, search or profile.
The in-person phone-number change (`docs/accounts.md`) is not part of this screen: its route needs an
account id, which staff are never shown, and a mistyped id would hand one patient's account to
another. Admins do not get the screen.

## How a visit ended

`no-show` and `completed` take no body and follow the same rules: only a `confirmed` appointment that
has started, otherwise `409` (`not_confirmed` or `not_started`). A second press is therefore refused
and changes nothing, and neither action can be undone here. Each writes one audit row
(`appointment.no_show` or `appointment.completed`) with ids and statuses only. On the schedule,
"Mark completed" asks for a confirmation first and "No-show" does not; the Appointments screen asks
before both.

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
