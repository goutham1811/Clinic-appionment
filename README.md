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
pip install -e '.[dev]'
cp ../.env.example .env                # defaults match docker-compose.yml
alembic upgrade head                   # schema, default policies and retention rows
python -m seed.load                    # demo clinic: 2 branches, 10 specialties, 30 doctors
uvicorn app.main:app_factory --factory --reload
```

`curl localhost:8000/health` checks PostgreSQL and Redis. `docker compose up` runs the whole
stack, including a Celery worker with the daily retention job.

## Test and lint

```bash
cd backend
pytest                                 # real PostgreSQL and Redis
ruff check . && ruff format --check .
```

Tests use `TEST_DATABASE_URL` and `TEST_REDIS_URL` (defaults match `docker-compose.yml`). The
suite drops and recreates the schema in the test database, so never point it at real data.

Every test can use these fixtures from `backend/tests/conftest.py`:

| Fixture | What it gives you |
|---|---|
| `db`, `seeded_db` | Real PostgreSQL, migrated; `seeded_db` also has the demo clinic. Emptied after each test. |
| `redis_client` | Real Redis, flushed before and after. |
| `clock` | A controllable clock: `clock.advance(minutes=5)`. Tests never wait in real time. |
| `sms` | The fake SMS provider: `sms.last_to(phone).body` reads the OTP. |
| `client` | A FastAPI test client wired with all of the above. |

## Layout

```
backend/app/        API, config, clock, database, patient login (app/auth), SMS and email provider interfaces, Celery jobs
backend/migrations/ Alembic migrations (0001 base schema, plan section 6; 0002 patient login)
backend/seed/       invented demo clinic data and its loader
backend/app/defaults.py  default policies and retention periods (installed by migration 0001)
backend/tests/      pytest suite
docs/               plan, deployment and data protection
```

Encryption in transit and at rest is described in `docs/deployment.md`.
