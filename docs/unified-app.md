# The unified app

The front end is one application, the Clinic Management System, served at `/` (`frontend/index.html`,
code in `frontend/src/app/`). It has one layout for everyone and a menu for each role. The role comes
from the server session at sign-in, and the server checks it again on every request; hiding a menu
entry is never the protection. How to run it is in [Running it locally](running-locally.md).

## Menus

The menus are one table, `MENUS` in `frontend/src/app/menu.js`. The first entry is where each role lands.

| Visitor (not signed in) | Patient | Staff | Admin |
|---|---|---|---|
| Patient Chat | Dashboard | Dashboard | Dashboard |
| Privacy (opens the notice) | Patient Chat | Appointments | Appointments (counts only) |
| Patient sign-in | My Appointments | Patient Management | Staff Management |
| Staff sign-in | Privacy | Staff Schedule (Schedule, Inbox) | Doctor Management |
| | | Privacy (the notice) | Services and Pricing |
| | | | Reports (Reports, Monitoring) |
| | | | Privacy Management (Retention, notice, Audit log) |
| | | | Settings (Branches, Shifts, Policies, Alerts) |

An admin never sees an appointment or a patient, only counts (plan decision 34). Staff screens never show
who a patient is.

The patient Dashboard counts the patient's own appointments and shows the next few, from the same data as
My Appointments. It loads once per visit, with no timer.

More detail: [Patient chat](chat.md), [Privacy](privacy.md), [Staff scheduling](staff-scheduling.md),
[Staff inbox](staff-inbox.md), [Admin configuration](admin-config.md).

## Signing in

| Role | Address | With |
|---|---|---|
| Patient | `/#/sign-in/patient`, or inside the chat | phone number, then the SMS code |
| Staff and admin | `/#/sign-in/staff` (one form for both) | email, password and authenticator code |

The demo accounts, their invented credentials and how to get each code on a local run are in
[Running it locally](running-locally.md#3-schema-demo-clinic-and-demo-logins). The session is kept in
memory only, so a reload signs out.

## Addresses

Every screen has a hash address: `/#/patient/...`, `/#/staff/...`, `/#/admin/...`, `/#/privacy/...` and
`/#/sign-in/...`. An address that needs a sign-in opens the form, and an address of another role's
screen is refused.

The addresses used before the switch (issue #237) still work:

| Old address | Opens |
|---|---|
| `/` (the staff portal) | the unified app; staff use "Staff sign-in" |
| `/admin.html` | `/#/sign-in/staff` |
| `/admin.html#/<page>`, for example `#/users` | `/#/sign-in/staff?next=admin/<page>`: the sign-in, then that page |
| `/chat.html` | `/#/patient/chat` |
| `/privacy.html#/memory`, `#/delete`, `#/sms`, `#/notice` | `/#/privacy/<the same page>`; the notice needs no sign-in |
| `/privacy.html` | `/#/privacy/memory` |
| `/app.html#/<address>` | `/#/<address>` |

**How the redirect works.** The four old pages are still built, as small static pages that run
`frontend/src/redirect.js`, which replaces the address with the matching one. There is no server rule:
the part after `#` never reaches a server, so only the browser can carry it over. The dev server, the
production build and any static host behave the same, and no rewrite can collide with an API path such
as `/admin/...` or `/privacy/...`. The redirect replaces the history entry, so Back does not return to
the old page. Without JavaScript, the old page shows a link. The tests are in
`frontend/e2e/entry.spec.js`.

## Screenshots

Taken on a local run with the seeded demo clinic. Every name, address and number is invented, and the
chat reply comes from the local scripted mode, not an AI model.

### Admin

Dashboard:

![Admin: Dashboard](screenshots/admin-dashboard.png)

Appointments (counts only):

![Admin: Appointments (counts only)](screenshots/admin-appointments.png)

Staff Management:

![Admin: Staff Management](screenshots/admin-staff-management.png)

Doctor Management:

![Admin: Doctor Management](screenshots/admin-doctor-management.png)

Services and Pricing:

![Admin: Services and Pricing](screenshots/admin-services.png)

Reports:

![Admin: Reports](screenshots/admin-reports.png)

Privacy Management, Retention:

![Admin: Privacy Management, Retention](screenshots/admin-retention.png)

Settings, Branches:

![Admin: Settings, Branches](screenshots/admin-settings-branches.png)

### Staff

Dashboard:

![Staff: Dashboard](screenshots/staff-dashboard.png)

Appointments:

![Staff: Appointments](screenshots/staff-appointments.png)

Patient Management:

![Staff: Patient Management](screenshots/staff-patient-management.png)

Staff Schedule:

![Staff: Staff Schedule](screenshots/staff-schedule.png)

Staff Schedule, Inbox:

![Staff: Staff Schedule, Inbox](screenshots/staff-inbox.png)

### Patient and visitor

Dashboard:

![Patient and visitor: Dashboard](screenshots/patient-dashboard.png)

Patient Chat:

![Patient and visitor: Patient Chat](screenshots/patient-chat.png)

My Appointments:

![Patient and visitor: My Appointments](screenshots/patient-appointments.png)

Privacy, what the assistant remembers:

![Patient and visitor: Privacy, what the assistant remembers](screenshots/privacy-memory.png)

Privacy notice, not signed in:

![Patient and visitor: Privacy notice, not signed in](screenshots/privacy-notice.png)

### Phone width

My Appointments:

![Phone width: My Appointments](screenshots/phone-patient-appointments.png)

The menu, open:

![Phone width: The menu, open](screenshots/phone-menu.png)
