# Admin configuration

Plan sections 6, 9.8 and 12; tests STF-17 to STF-20 and AVL-10 in
`backend/tests/test_admin_config.py`. Admin is a configuration role: none of these routes
returns patient data. Every route needs an admin session (`403` for staff and the privacy
officer, `401` with no session). The rules live in `backend/app/admin_config.py`.

Every change runs in one transaction with its audit entry (`admin.<thing>.<verb>`, actor
`user:<id>`, `before` and `after`). A refused change leaves nothing behind. Audit entries never
hold passwords, TOTP secrets, or an account's name or email address.

The admin screens below also open inside the unified app, `frontend/app.html` (`/app.html`, issue #217), under
addresses such as `#/admin/users`. There staff and admins share one sign-in form and the role the
server returns chooses the menu.

The admin dashboard (issue #227) opens only there, at `#/admin/dashboard`: tiles, a branch table and
two charts from `GET /admin/dashboard`, each chart with the same figures as a table. Its "recent
activity" panel reads `GET /admin/audit` and lists changes to settings only, never appointment,
booking, account, handoff, consent or privacy events.

The unified app groups the same admin screens under these menu entries (issue #232); an entry with
more than one screen has links between them at the top of the page:

| Menu entry | Screens |
|---|---|
| Appointments | counts only, below |
| Staff Management | Users |
| Doctor Management | Doctors |
| Services and Pricing | Services and prices |
| Reports | Reports, Monitoring |
| Privacy Management | Retention, the privacy notice, Audit log |
| Settings | Branches, Shifts, Policies, Alerts |

Break-glass access is not in the menu: the API refuses it to an admin.

Appointments (`#/admin/appointments`, only there) shows counts and never an appointment or a patient
(plan decision 34, STF-08). Today's counts by branch and by status come from `GET /admin/dashboard`.
A period's counts by branch, status and date come from `GET /admin/reports`, which gives one total per
period, so the chart by date asks once per day and is drawn for periods of 2 to 14 days. Every chart
has the same figures as a table.

Screens (issue #171): the admin portal is `frontend/admin.html` (`/admin.html` in the dev server). It
signs in through `POST /staff/auth/login` with the authenticator code and takes only the `admin`
role. Branches (add, edit, staffed hours, activate and deactivate, with the `missing` reasons in
plain words) and Shifts have screens, and so do:

- Services and prices: add a service (`POST /admin/services`, the specialty chosen by name from
  `GET /admin/specialties`), edit every field `PATCH` takes, take off sale (with a confirm step) and
  put back on sale. The page shows the price as the API returns it, and each service's specialty.
- Doctors: add a doctor (`POST /admin/doctors`: branch, specialty and shift chosen by name, the
  working days, which start as all seven, the services on sale to offer, and a bio), edit the name
  and bio, activate and deactivate (with a confirm step), and a details view
  from `GET /admin/doctors/{id}` with the working days and the services offered. There the per-doctor
  price is set or cleared, a service is offered (`PUT`) or stopped (`DELETE`, with a confirm step),
  and the doctor is moved to another shift (`shift_id` on `PATCH`) or, with a confirm step, to another
  specialty (`specialty_id` on `PATCH`), both by name. When appointments are in the way, the page
  says how many and nothing else about them. When the doctor still offers services of the old
  specialty, it names the ones to stop offering first. Before it saves a shift or asks about a specialty,
  the page reads the doctor again, so a move another admin made meanwhile is seen. A shift, specialty or
  price form that still shows the old value after another admin changed it saves nothing, and shows the new one.
- Policies: the typed value, the title and the text. A refused value is shown with the limits the
  API names; the saved notice gives the new version number. No route reads earlier versions.
- Retention: every kind of record with how long it is kept, and its period changed in whole days. Before
  it saves, the page reads the periods again. A form that still shows the old period after another admin
  changed it saves nothing, and shows the new one. A shorter period is behind a confirm step that says
  older records are deleted for good at the next retention run, and the saved notice says so again. When
  a save gets no answer or a 5xx, the page says that it may or may not be saved, and reads the periods
  again on the next Save, on Cancel, or when another form is opened. What the assistant remembers is
  kept until the patient deletes it, so it is shown as fixed. So is every other class the API lists with
  `editable` `false`, and a class the wording file does not know: they have no button and no input.
- Users: the accounts with role, branch, last sign-in, whether each is turned on and whether it is
  locked; add a staff or admin account; unlock a locked account (with a confirm step; the API
  refuses your own). The TOTP secret and setup link of a new account are hidden until asked for and
  kept in the portal's memory only: moving between pages keeps them. They are gone once closed (with
  a confirm step), on signing out (which asks first while they are open), when the session ends or
  on reload. Change the role of a staff or admin account, or turn it off or on
  (`PATCH /admin/users/{id}`), each with a confirm step that says what will happen. From admin to staff asks
  for the branch first. The refusals are under "Changing a role or turning an account off" below.
- Alerts: the lockout alerts from `GET /staff/alerts`, with the staff account, the time and whether
  it is still locked.
- Reports: counts and rates for the days chosen (the last 30 to begin with), for one branch or for
  each branch and all together, from `GET /admin/reports`. "Questions answered" for people who were
  not signed in is FAQ answers, not urgent messages. Urgent messages sent without signing in are
  shown on their own, as the total and by what found them; "All branches together" also says how
  many had no known branch. They are counts, not a rate, and the page says why (see
  "Anonymous-urgent counts" below).
- Monitoring: the counts since the server started and the recent alert codes with their times, from
  `GET /admin/monitoring`. Urgent messages sent without signing in are a count here, for all branches
  together and only since the server started; the Reports page has them by branch and date. No
  route serves them as a rate.
- Audit log: `GET /admin/audit`, read only, with the actions, fields and people in plain words, a
  choice of the kind of change, and older entries on request. A field the wording file has no words
  for is said to have changed, without its name or value. When only the accounts cannot be loaded, the
  entries show account numbers instead of names.

Retention, reports and the audit log offer "Try again" when their first load fails.

A refused add is shown in plain words with the limits the API's refusal names, and focus goes to
the field it is about. When a refused doctor or service comes back late, focus stays where it is if
the admin has moved on to another form. `GET /admin/specialties` lists the specialties (#183) for
the Add doctor and Add service screens and a doctor's specialty change.
`PUT /admin/policies/{key}` refuses an empty or `null` text, so the optional text of a typed policy
can be changed but not removed once set.
All the wording on the pages is in
`frontend/src/admin/admin-text.json`.

| What | Route | Notes |
|---|---|---|
| Branches | `GET/POST /admin/branches`, `PATCH /admin/branches/{id}` | A new branch is **inactive**. Staffed hours are `{"days": "daily" or ["mon".."sun"], "from": "HH:MM", "to": "HH:MM" or "24:00"}`, the form the handoff desk reads (`app/staffed_hours.py`). |
| Go live | `POST /admin/branches/{id}/activate`, `.../deactivate` | Activation needs staffed hours and an active doctor (`422`, with `missing`). From then on `/branches`, `/doctors` and `/availability` offer it: no deploy. Deactivation is refused while confirmed appointments are upcoming (`409`, a count only). |
| Shifts | `GET/POST /admin/shifts`, `PATCH /admin/shifts/{id}` | Start and end must differ (`422`, also on a patch). A shift that doctors work cannot be edited (`409 shift_in_use`): changing a doctor's hours with appointments booked is the staff conflict check (D9). |
| Doctors | `GET/POST /admin/doctors`, `GET/PATCH /admin/doctors/{id}` | `GET /admin/doctors/{id}` adds `working_hours` (branch-local `weekday`, `start_time`, `end_time`) and the assigned `services` with price and `price_override`; configuration only, `404` if unknown. Creating one generates `working_hours` from the shift for the chosen weekdays (default all seven). Deactivation is refused with upcoming appointments. A `shift_id` patch regenerates `working_hours` from the new shift on the weekdays the doctor works now and is refused with the staff conflict list (`409 appointment_conflicts`, D9) while confirmed appointments would be stranded; `404` for an unknown shift. It is audited as `admin.doctor.update` with the shift before and after. A `specialty_id` patch moves the doctor to another specialty: `404` for an unknown one; `409 has_upcoming_appointments` (a count only) while the doctor has confirmed appointments that have not ended for services of the old specialty; then `409 specialty_services_assigned` while they still offer services of it, with or without their own price, listed in `services` (`service_id`, `name`, `price_override`). Unassign those services first. The current specialty changes nothing. It is audited as `admin.doctor.update` with the specialty before and after. |
| Services and prices | `GET/POST /admin/services`, `PATCH /admin/services/{id}` | The price is the "from" price the catalog quotes. A new service starts on sale. |
| Specialties | `GET /admin/specialties` | Each specialty's `id` and `name`, in name order, for choosing one when adding a doctor or a service. Read-only. |
| Per-doctor price | `PUT /admin/doctors/{doctor_id}/services/{service_id}` | `{"price_override": "900.00"}` sets it, `null` clears it. Also offers the service from that doctor. |
| Unassign a service | `DELETE /admin/doctors/{doctor_id}/services/{service_id}` | Stops offering it from that doctor and clears their override. `404` if they do not offer it; refused (`409`, a count only) while that doctor has confirmed appointments for the service that have not ended. Audited as `admin.doctor_service.unassign`. |
| Policies | `GET /admin/policies`, `PUT /admin/policies/{key}` | Typed values for the keys the backend reads (`POLICY_RULES`), text for any other key. Gates read the table on every request, so a new value applies at once. Saving the current value changes nothing. |
| Retention | `GET /admin/retention`, `PUT /admin/retention/{data_class}` | How many days each data class is kept (`keep_days`, `null` for never deleted by age) and whether that can be changed (`editable`). `{"keep_days": 60}` changes one. See below. |
| Accounts | `GET/POST /admin/users` | Staff (one branch) or admin. The response carries the TOTP secret and `otpauth://` link once; nothing returns them again. A second branch means a second account. The list gives `active` for each account. |
| Change an account | `PATCH /admin/users/{id}` | `role` (`staff` or `admin`), `active`, or both, for a staff or admin account. Any other account or an unknown id is `404`. The answer is the account's row as the list gives it. See below. |
| Dashboard | `GET /admin/dashboard` | No parameters. `overall` counts and one line per branch (`branch_id`, `name`, `date`, `counts`). `date` is the branch's current local day; appointments, completed, cancelled and no-show are that day's and equal the Reports figures for it. The other counts are not tied to the day; `backend/app/dashboard.py` defines each. Numbers only, no patient data. Read-only. |
| Reports | `GET /admin/reports` | `start` and `end` (branch-local dates, end excluded, 366 days at most; `422` otherwise) and an optional `branch_id`. Counts and rates per branch and overall; `backend/app/reports.py` defines each figure. Read-only. |
| Audit log | `GET /admin/audit` | Configuration changes and staff-account events, newest first, with `before` and `after`. See below. Read-only. |

Prices and policy text are versioned. `price_versions` has one numbered history per service
price and one per doctor override (a null price is a cleared override); `policy_versions` has
one per policy. Something that existed before its first admin change becomes version 1 with no
author. The audit log records who changed what.

## Retention periods

`GET /admin/retention` lists every row of the `retention` table. `editable` is `true` only for a class
the retention job deletes by age; it is `false` for a class the job does not delete and for one kept
until the patient deletes it, and `PUT` refuses both (`409`, see below).

`PUT /admin/retention/{data_class}` takes `keep_days`, a whole number from 1 to 3650, and answers with
the class, its period, `shortened` and a `message`. The change deletes nothing; the next retention run
follows the new value (PRV-04). When the new period is shorter than the old one, or the class had
none, `shortened` is `true` and the `message` says that the next run deletes what is past the new
period; otherwise it is `null`. Saving the current value changes nothing. A change is audited as
`admin.retention.update`, with `keep_days` before and after.

| Refusal | Status | When |
|---|---|---|
| validation error at `keep_days` | `422` | Not a whole number (text, decimals and `null` included), below 1 or above 3650. |
| `not_found` | `404` | The data class is not in the table. A class is never added from here. |
| `kept_until_deleted` | `409` | `memory_fact`: it is kept until the patient deletes it (plan section 12). |
| `retention_not_enforced` | `409` | The retention job has no purger for the class, so a period would not be honoured. |
| `handoff_text_outlives_metadata` | `409` | The change would keep `handoff_text` longer than `handoff_metadata`. The text is deleted with its ticket, so its period can be equal or shorter, never longer. No limit (`null`) counts as longer than any number. |

Read [Changing a retention period](runbook.md#changing-a-retention-period) before changing one.

## Anonymous-urgent counts

An urgent message from someone who has not signed in opens no ticket (D45). It adds one to
`anonymous_urgent_counts` for its day, branch and stage, so the count survives a restart. The row
holds nothing else: no text, address, phone or session. If the write fails, or the table is locked or
slow for more than 500 ms, the emergency guidance still shows, that event is missing from the report,
and the log has `anonymous_urgent_count_failed`.
Counting starts with the release that added this; earlier events are not in the table.

`GET /admin/reports` serves the counts in two places:

- `anonymous_urgent` on each branch and on `overall`: `total`, and `by_stage` with `keyword` and
  `classifier` (the pre-screen) and `model` (an agent, when the pre-screen let it through).
  Every stage is present, zero when nothing was counted. For a single day, ask for a one-day range.
- `anonymous_urgent_no_branch`: the same shape, for events whose branch was missing or unknown. They
  are dated in India time and are part of `overall`. When `branch_id` is given this is `null` and
  `overall` leaves them out.

These are messages, not people: one visitor who sends two urgent messages counts twice.

No rate is served. A rate needs the number of anonymous messages per branch and day, and nothing
stores it: `conversation_outcomes` has only the anonymous sessions that got an FAQ answer,
`agent_runs` has no branch, and the anonymous caps are short-lived totals in Redis.

There is no new refusal: the route keeps its `401`, `403` and `422`. The counts are deleted after 3
years (see [privacy.md](privacy.md)).

## Changing a role or turning an account off

`PATCH /admin/users/{id}` changes nothing but the role, the branch that follows from it and the
active state. A change to what is already there is accepted and not audited.

- `admin` to `staff` needs `branch_id`. `staff` to `admin` clears the branch. The new role applies at
  once, also to sessions already open. To move a staff account to another branch, create a second
  account.
- `active: false` ends every session of the account, and it can no longer sign in
  ([staff-auth.md](staff-auth.md)). `active: true` lets it sign in again; old sessions stay ended.
- The caller must still be an active admin when the change is made. One who is turned off or made
  staff while their request waits for another admin's change is refused, and nothing changes.
- Audited as `admin.user.update`, with `role` and `branch_id`, `active`, or all three, before and
  after. The entry never holds a name or an email address.

| Refusal | When |
|---|---|
| `409 cannot_change_self` | An admin changes their own role or active state. |
| `409 last_active_admin` | No other active admin would be left. An admin in a temporary lock counts as active. Admin rows are locked for the change, so two admins cannot remove each other at once. |
| `403 forbidden` | The caller is not an admin, or stopped being an active admin while the request waited. `last_active_admin` is answered first when both apply. |
| `422 branch_required` | An admin becomes staff and no `branch_id` is sent. |
| `422 branch_not_allowed` | A different `branch_id` is sent for an account that is already staff. |
| `404 not_found` | The account, or the branch, does not exist or cannot be changed here. |
| `422` (validation) | The body is empty, has a null or another field, names another role, or sends `branch_id` without `role: "staff"`. |

## Reading the audit log

`GET /admin/audit` takes these optional filters:

- `start` and `end`: instants with a timezone (`2026-03-02T00:00:00+05:30`), start included, end
  excluded. A bare date is refused (`422`), because the log covers every branch's timezone.
- `actor`: the exact actor as served, such as `user:12`, or `unknown` for logins with an email that
  matches no account.
- `action`: a prefix, such as `admin.doctor` or `staff.login`.
- `limit`: 50 by default, 100 at most (`422` above that).
- `before`: the previous page's `next_before`, which is `null` on the last page.

It serves only the exact action names in `ADMIN_VISIBLE_ACTIONS` (`backend/app/audit.py`): the
`admin.*` changes on this page, schedule changes made by staff (`doctor.shift_changed`,
`working_hours.changed`, `time_off.created`, `time_off.removed`), agent rollout changes
(`rollout.canary`, `rollout.promote`, `rollout.rollback`, `rollout.disable`, `rollout.enable`), and
staff logins, logouts, locks and unlocks. A new action stays hidden until it is added there, after a
check that its rows cannot hold patient data. The reason typed for a break-glass unlock is left out
of the response, since it is free text. The reason typed for time off is never in the audit log.

A login entry shows the account and the outcome only (`result`, with a fixed `reason` code on a
failure). Hashed IP addresses are not served, and a login with an unknown email has the actor
`unknown` in place of the hash of that email. Both hashes stay in `audit_log`, so the route can be
widened later if admins need to correlate suspicious logins.
An unlock run from the command line has the actor `operations:<operator>`, the name that the operator
gave (see [staff-auth.md](staff-auth.md)).

Not served because the rows carry account, profile, appointment or ticket ids, phone digits or
typed reasons: `account.*`, `walk_in.*`, `privacy.*`, `appointment.*`, `booking.*`, `hold.*`,
`reschedule.discarded`, `cancel.discarded`, `waitlist.*`, `handoff.*` and `consent.*`.
Also not served: `rollout.state_unreadable`, because it is a system fault, not a configuration
change, and its reason comes from an exception.
