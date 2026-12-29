# Clinic Appointment Platform

A two-branch, 24-hour clinic in India: one chatbot for booking, rescheduling and cancelling,
plus staff and admin portals. The plan is `docs/plan.md`. This repo currently holds the
foundation: the FastAPI backend scaffold, the base schema, seed data, jobs and the test harness.

## Run it

Needs Python 3.11+ and Docker.

```bash
docker compose up -d db redis          # PostgreSQL 16 and Redis 7 (also creates the test database)
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]' -e ../assistant   # the backend imports the assistant package
cp ../.env.example .env                # defaults match docker-compose.yml
alembic upgrade head                   # schema, default policies and retention rows
python -m seed.load                    # demo clinic: 2 branches, 10 specialties, 30 doctors
python -m seed.dev_users               # local only: demo staff, admin and patient logins
uvicorn app.main:app_factory --factory --reload
celery -A app.jobs.celery_app.celery_app worker --beat --loglevel=INFO   # second terminal: scheduled jobs
```

The full fresh-clone guide (front end, demo logins, reading the patient sign-in code, the
keyless local chat, every test suite) is `docs/running-locally.md`.

`curl localhost:8000/health` checks PostgreSQL and Redis. `docker compose up` runs the whole
stack, including a Celery worker with its scheduled jobs (retention, handoff auto-close, pending cleanup, SMS reminders).

## Test and lint

```bash
cd backend
pytest                                 # real PostgreSQL and Redis
ruff check . && ruff format --check .
```

Tests use `TEST_DATABASE_URL` and `TEST_REDIS_URL` (defaults match `docker-compose.yml`). The
suite drops and recreates the schema in the test database, so never point it at real data.

### Traceability to the plan

Name the Appendix A ID on the test itself: in the function name (`test_auth_01_...` or
`test_auth01_...`), the test's docstring (`"""RTE-18: ..."""`), a `#` comment directly above it, a
`# ---- AUTH-02 -- section` divider above a group, or a Playwright `test("PRV-10: ...")` title or
`//` comment (`.ts`, `.tsx`, `.js`, `.jsx`, `.mjs`). Shorthand such as `test_urg_11_and_12_...` and
ranges such as `AUTH-01 to AUTH-04` are expanded. Module and class docstrings do not count, so a
note like "this file does not test URG-01" never covers an ID.

```bash
python backend/scripts/check_traceability.py --all   # no dependencies; CI runs it without --all
```

It fails when a P0 ID in `docs/plan.md` A.3 to A.7 has no test. P0 IDs that had no test when the
check was added are listed in `backend/scripts/traceability_known_gaps.txt`; remove an ID from
that file when you add its test (the check fails if a listed ID is already covered).

Every test can use these fixtures from `backend/tests/conftest.py`:

| Fixture | What it gives you |
|---|---|
| `db`, `seeded_db` | Real PostgreSQL, migrated; `seeded_db` also has the demo clinic. Emptied after each test. |
| `redis_client` | Real Redis, flushed before and after. |
| `clock` | A controllable clock: `clock.advance(minutes=5)`. Tests never wait in real time. |
| `sms` | The fake SMS provider: `sms.last_to(phone).body` reads the OTP. |
| `client` | A FastAPI test client wired with all of the above. |

## Assistant spike (plan 8.8)

`assistant/` holds the orchestrator, the Booking Agent and a stub backend, built to test the
multi-agent design against fixed thresholds before the full build. Its tests need no database,
no key and no network:

```bash
cd assistant
pip install -e '.[dev]'
pytest
ruff check . && ruff format --check .
```

The real-model run spends money, needs `ANTHROPIC_API_KEY` in your shell and never runs in CI:
`python -m assistant.spike --out /tmp/spike-results`. A provisional run on a Gemini free key
uses `--provider gemini` and `GEMINI_API_KEY`. How it measures, how to set the key, and the
recorded result and decision, are in `docs/agents.md`.

## Layout

```
backend/app/        API, config, clock, database, patient and staff login (app/auth), handoff tickets, urgent escalation and the staff inbox (handoffs.py, staffed_hours.py), booking holds and confirm (bookings.py), the waitlist and its SMS offers (waitlist.py), staff scheduling (staff_schedule.py), SMS and email provider interfaces, SMS confirmations and durable reminders (reminders.py, consent.py), Celery jobs
backend/migrations/ Alembic migrations (0001 base schema, plan section 6; 0002 patient login, 0003 staff login, 0004 accounts, 0005 handoffs, 0006 admin configuration, 0007 booking reminders, 0008 urgent escalation, 0011 waitlist branch)
backend/seed/       invented demo clinic data and its loader
backend/app/defaults.py  default policies and retention periods (installed by migration 0001)
backend/tests/      pytest suite
frontend/           Vite and React: the unified app shell with a menu and live notifications per role, the staff and admin dashboards, the patient's My Appointments, the admin's appointment counts, the staff Appointments and Patient Management (app.html, src/app), the staff portal (calendar, time off, hours, handoff inbox), the patient chat (chat.html and inside the unified app, see docs/chat.md) and the patient privacy pages (privacy.html and inside the unified app, see docs/privacy.md), with a thin Playwright check
assistant/          orchestrator, Booking Agent, stub backend, the spike harness and the urgent pre-screen (tests alongside)
evals/cases/        labelled eval cases (routing/spike-100.jsonl is the 100-message spike set; the safety and flow case sets, held-out routing set and urgent set are described in docs/launch-gates.md)
docs/               plan, deployment and data protection, staff sign-in and break-glass, accounts and walk-ins, admin configuration, staff inbox, staff scheduling, patient chat, monitoring and the outage runbook (docs/runbook.md), launch gates and the launch-run runbook (docs/launch-gates.md)
```

Urgent alerts to the branch emergency contact are delivered at-least-once: the escalation commits with the alert marked pending, and a failed or long-pending alert is retried by the next urgent message. A rare duplicate alert is accepted; a silent loss is not.

Encryption in transit and at rest is described in `docs/deployment.md`.
