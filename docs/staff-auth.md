# Staff and admin sign-in

Plan section 12 (D21, D39, D47). This page is how staff, admin and privacy-officer logins
work, and the break-glass step for a locked last admin. The rules live in
`backend/app/auth/staff.py` and are tested in `backend/tests/test_staff_auth.py` and
`test_staff_lockout.py`. There is no doctor login in v1 (D22): only `staff`, `admin`,
`privacy_officer` and `agent_operator` accounts can hold a password and an authenticator secret.

## Sign-in

`POST /staff/auth/login` takes `email`, `password` and `totp_code`. All three are required;
a password alone never opens a session. Any failure returns the same `401` body, whichever part
was wrong and even when the account is locked or turned off, so the response never says the account
exists, is locked or is inactive.

- The authenticator is standard TOTP: 6 digits, 30-second steps, one step of clock drift either
  way. A code works once (replaying a used code fails).
- The password is stored as a scrypt hash. The TOTP secret is encrypted with
  `MFA_ENCRYPTION_KEY` before it is stored. Hosted environments refuse to start without that key.
  Losing the key means every staff member must enrol their authenticator again.
- A session ends after 30 idle minutes. There is no remembered device.
- The unified app's top bar shows one live figure for the signed-in user (issue #233,
  `frontend/src/app/Notifications.jsx`): open alerts for an admin, open tickets for staff
  (`GET /staff/handoffs`), the state of the current request for a patient (`GET /handoffs/current`).
  An alert is open while its account is still locked, as the Alerts screen marks it
  (`GET /staff/alerts` with `GET /admin/users`), so the figure goes down after an unlock or when the
  lock ends. The server sends the newest 100 alerts, so 100 open ones are shown as "100+".
- For staff and admins the figure is asked for once a minute, and is updated when a screen loads the
  ticket list or the users list. Every request restarts the server's idle time, so the once-a-minute
  requests stop, and the figure is hidden, after 5 minutes with no key, pointer or scroll. They do not restart
  the browser's own idle timer. For a patient it is never asked for on a timer (see `docs/chat.md`).
  On an error the figure is hidden, not kept.
- `POST /staff/auth/logout` ends the caller's own session on the server at once, so its token stops
  working. Other sessions of the same account stay open. It is written to `audit_log`
  (`staff.logout`) with the account id and no token. The "Sign out" button in the
  portals and in the unified app calls it and signs the browser out at once. If the call fails, the
  portal's sign-in form (in the unified app, the top bar's notifications area) says the sign-out
  could not be confirmed, because the session may still be open on the server. A `401` shows no
  notice: the session had already ended.
- Every login attempt, successful or not, is written to `audit_log` (`staff.login`). Entries hold the
  account id, the result, a coarse reason and a keyed hash of the client IP. They never hold
  passwords, codes or email addresses.

## Lockout

- Five failed logins in a row (wrong password or wrong code) lock the account for 15 minutes.
- The lock is a fixed window. Attempts made while locked, even with the right password and code,
  do not extend it and do not raise the counter. The account unlocks 15 minutes after the lock
  was set, on its own.
- A successful login resets the counter. When a lock runs out, the next run of five starts from
  zero.
- A lock writes `staff.account_locked` to the audit log, adds a row to `admin_alerts` and emails
  the other admins (no name, address or credential in the message). An admin reads the alerts at
  `GET /staff/alerts`, shown on the admin portal's Alerts page. The person locked out sees only the generic error.
- A lock ends every open session of that account at once, and a session of an account that is
  locked is refused as signed out.

## Accounts turned off

An admin turns a staff or admin account off and on with `PATCH /admin/users/{id}`
([admin-config.md](admin-config.md)). Turning it off ends every open session of that account at once.
Sign-in then gives the generic `401`; the attempt is audited with the reason `inactive` and never
counts towards a lock. Unlocking an inactive account does not turn it on. An inactive admin gets no
lockout emails and does not count as another admin who could unlock the last one.

## Unlocking

| Who | How | Rules |
|---|---|---|
| An admin | `POST /staff/users/{id}/unlock` | Works on staff, admin, privacy-officer and agent-operator accounts. An admin can unlock another admin, never their own account (`403`). Audited as `staff.unlock`. |
| The privacy officer | `POST /staff/users/{id}/break-glass-unlock` with a `reason` | Only for an admin account that is the last one able to sign in. Refused with `409` when another active admin is not locked. A reason under 20 characters is refused. Audited as `staff.break_glass_unlock` with the reason. |
| Operations | `python -m app.auth.break_glass` (below) | Same rules and audit as the privacy officer, for when no officer can sign in. |

## Break-glass: the last admin is locked

Use this only when every active admin account is locked (or there is one and it is locked) and
waiting 15 minutes is not acceptable. If another admin can sign in, they unlock the account
from the portal instead.

1. Confirm who is asking, in person or by a call back to a number already on file. Never act on
   an unverified request.
2. Either the privacy officer signs in and calls `POST /staff/users/{admin_id}/break-glass-unlock`
   with `{"reason": "..."}`, or operations runs, from `backend/` with the production
   `DATABASE_URL` set:

   ```bash
   python -m app.auth.break_glass --email ADMIN_EMAIL --operator YOUR_NAME --reason "Ticket 123: sole admin locked out"
   ```

3. The reason is required and is written to the audit log with the actor (the officer's account
   or `operations:YOUR_NAME`). Put a ticket number or a plain sentence in it, at least 20 characters. Do not paste personal data (names, phone numbers, health details).
4. The admin can sign in at once. Check the `staff.account_locked` entries around that time for
   signs of someone guessing the password, and have the admin change their password if there are.

## Creating accounts

`app.auth.staff.create_staff_user` creates a login and returns the TOTP secret and the
`otpauth://` link once. It refuses any role other than the four above. The admin portal's
Users page calls it through `POST /admin/users` for staff and admin accounts. Privacy-officer
and agent-operator accounts, and the first admin, are created from a Python shell with a database connection.
