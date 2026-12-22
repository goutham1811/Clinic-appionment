# Running it locally

A fresh clone to a working local stack: backend, Celery worker, staff portal, patient chat, demo
logins, the sign-in code for a patient, and every test suite. Everything here is local only. The
passwords, phones and secrets are invented and published in this file, so none of it may ever
point at real data, a real SMS provider or a hosted environment.

Needs Python 3.11+, Node 22+ and Docker.

## 1. PostgreSQL and Redis

First check that nothing else holds the ports this guide uses (a clash makes the portal and
`curl localhost:8000/...` talk to the wrong server):

```bash
ss -ltnp | grep -E ':8000|:5432|:6379'
```

```bash
docker compose up -d db redis     # PostgreSQL 16 on 5432 (also creates clinic_test) and Redis 7 on 6379
```

If those ports are taken, run your own containers on other ports and set `DATABASE_URL` and
`REDIS_URL` to match (and `TEST_DATABASE_URL` / `TEST_REDIS_URL` for the tests).

## 2. Install

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]' -e ../assistant     # the backend imports the assistant package at startup
cp ../.env.example .env                      # the defaults match docker-compose.yml
```

The safe example `.env` is `.env.example`. For this guide these lines matter:

```
ENVIRONMENT=local
DATABASE_URL=postgresql+psycopg://clinic:clinic@localhost:5432/clinic
REDIS_URL=redis://localhost:6379/0
SMS_PROVIDER=fake
ASSISTANT_MODE=local-scripted      # uncomment to chat without a model key (section 6)
```

No key is needed for anything in this guide. Leave `ANTHROPIC_API_KEY` unset.

## 3. Schema, demo clinic and demo logins

```bash
alembic upgrade head              # schema, default policies, retention rows
python -m seed.load               # 2 branches, 10 specialties, 30 doctors (safe to repeat)
python -m seed.dev_users          # one staff user, one admin, three demo patients (safe to repeat)
```

`seed.dev_users` refuses to run unless `ENVIRONMENT=local`, and the app never imports it, so no
server can create these accounts. It prints the logins and the authenticator (TOTP) secrets.

| Who | Login | Password | Second factor |
|---|---|---|---|
| Staff (first branch) | `staff@clinic.invalid` | `demo-password-123` | authenticator code |
| Admin | `admin@clinic.invalid` | `demo-password-123` | authenticator code |
| Patient 1 (has a child profile) | phone `+910000007001` | none: a code by SMS | |
| Patient 2 | phone `+910000007002` | none: a code by SMS | |
| Patient 3 | phone `+910000007003` | none: a code by SMS | |

Current authenticator code, with no phone app needed (each code is accepted once, so wait for the
next 30-second code if a login says the code was used):

```bash
python -m seed.dev_users code staff
python -m seed.dev_users code admin
```

To use a phone app instead, add the printed secret to it as a time-based (TOTP) entry.
A code shown as `215 649` or `215-649` works as typed; the login ignores spaces and dashes.

If a login fails with the same 401 each time, check these in order:

- **Key.** The backend and `python -m seed.dev_users` must use the same `MFA_ENCRYPTION_KEY`.
  They do if neither sets it. If they differ, `seed.dev_users` prints one line saying so and exits
  with 1; use the same key for both, or reset the local database.
- **Lockout.** Five wrong attempts lock the account for 15 minutes. Running
  `python -m seed.dev_users` again clears the lockout.
- **Used code.** Each code is accepted once; wait for the next 30-second code.

## 4. Run the backend and the worker

```bash
uvicorn app.main:app_factory --factory --reload          # http://localhost:8000
celery -A app.jobs.celery_app.celery_app worker --beat --loglevel=INFO    # second terminal
```

`curl localhost:8000/health` checks PostgreSQL and Redis. The worker runs the scheduled jobs
(retention, handoff auto-close, pending cleanup, SMS reminders). `docker compose up` runs the
backend and worker in containers instead; it builds from the repository root because the image
includes the `assistant/` package.

## 5. Run the front end

```bash
cd frontend
npm ci
npm run dev                       # http://localhost:5173, proxies to the backend on port 8000
```

If the backend is not on port 8000, start the portal with `BACKEND_URL=http://localhost:<port> npm run dev`.

| Page | Address | Sign in with |
|---|---|---|
| Staff portal (Schedule, Inbox) | http://localhost:5173/ | staff login above plus its authenticator code |
| Admin portal (Branches, Shifts, Services and prices, Doctors, Policies) | http://localhost:5173/admin.html | the admin login above plus its authenticator code |
| Patient chat | http://localhost:5173/chat.html | a demo patient phone, then the SMS code (below) |
| Privacy: what the assistant remembers | http://localhost:5173/privacy.html#/memory | a demo patient phone, then the SMS code |
| Privacy: delete my data | http://localhost:5173/privacy.html#/delete | a demo patient phone, then the SMS code |
| Privacy: SMS reminders | http://localhost:5173/privacy.html#/sms | a demo patient phone, then the SMS code |
| Privacy notice and complaint contact | http://localhost:5173/privacy.html#/notice | nothing (no sign-in) |

Careful with the "Delete my data" page: it really runs the deletion on the demo patient you sign in
as. Re-run `python -m seed.dev_users` to bring the demo patients back.

The admin login now works in the portal at `/admin.html`, on the same `/staff/auth/login` as the staff
portal, and it accepts only an admin (the staff portal still refuses an admin). Branches, Shifts,
Services and prices (with Add service), Doctors (with Add doctor) and Policies have screens; users,
reports and monitoring are still on the API only (the `/admin/...` routes, see `docs/admin-config.md`).
Changing a doctor's shift is available through the API (`shift_id` on `PATCH /admin/doctors/{id}`,
#184) with no screen yet; changing a doctor's specialty has no route yet (#185). An audit view of configuration changes has no route yet
(#174), and retention (#175) has no route or screen yet.

## 6. Patient sign-in code and the local chat

The fake SMS provider keeps messages in the memory of the backend process. On a local server with
the fake provider, and nowhere else, read the latest message sent to a phone:

```bash
curl -s -X POST localhost:8000/__dev/last-sms -H 'content-type: application/json' \
  -d '{"to": "+910000007001"}'          # {"to": ..., "body": ..., "code": "123456"}
```

Request the code in the chat page (or `POST /auth/otp/request`), then read it here and type it
in. The route exists only when `ENVIRONMENT=local` and `SMS_PROVIDER=fake`; in every other setting it
is not registered, and a request gets 404. It never logs a message body, and it takes the phone in a POST body so the number is not in the access log.

The chat answers on a normal start only if a model is wired. For a local run without a key, set
`ASSISTANT_MODE=local-scripted` (restart the backend). That mode is a fixed script, not an AI model:
every reply says "Local scripted mode", it books the first open time when a signed-in patient says
"book an appointment", it answers everything else with a one-line hint, and the urgent
pre-screen still runs on every message (with a keyword check instead of a model). The backend
refuses to start with it outside `ENVIRONMENT=local`. Without it, `/assistant/turn` returns 503
`assistant_unavailable`, as designed. The Confirm button still books, and typed words never do.

## 7. Tests

```bash
# backend: real PostgreSQL and Redis (the suite recreates the test database schema)
cd backend && pytest && ruff check . && ruff format --check .

# assistant: no database, no key, no network
cd assistant && pip install -e '.[dev]' && pytest && ruff check . && ruff format --check .

# browser check: thin Playwright (includes an axe accessibility scan and a keyboard-only walk), backend stubbed or run by the test (backend/e2e_server.py)
cd frontend && npx playwright install chromium && npm run test:e2e
```

The backend load test (fake model and SMS, scratch database) is in `docs/load-test.md`.

The image check CI runs, locally: from the repository root,
`docker build -f backend/Dockerfile -t clinic-backend .`, then run it with `DATABASE_URL`,
`REDIS_URL` and `ENVIRONMENT=local` set and call `/health`.

## What is still missing or limited

- Admin screens: Branches, Shifts, Services and prices (with Add service), Doctors (with Add doctor) and Policies exist. Users, reports and monitoring are API-only until their pages land (issue #171). An audit view of configuration changes has no read route yet (#174), and retention has no route yet (#175). Changing a doctor's shift is available through the API (`shift_id` on `PATCH /admin/doctors/{id}`, #184) with no screen yet; changing a doctor's specialty has no route yet (#185); see [Admin configuration](admin-config.md).
- The Celery worker has its own in-memory fake SMS provider. A message the worker sends (such as a
  reminder) cannot be read with `/__dev/last-sms`, which reads the backend process only. Login
  codes are sent by the backend, so those work.
- The fake SMS memory is cleared when the backend restarts (`--reload` restarts it on a code change).
- Local scripted mode books only the first open time of the first doctor in the demo data. A real
  model needs `ANTHROPIC_API_KEY`, which this guide deliberately does not use.
