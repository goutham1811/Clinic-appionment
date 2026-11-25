# Clinic appointment platform

An appointment platform for a two-branch clinic: a patient chat assistant, a clinic backend, and staff and admin portals.
The full plan is in [`docs/plan.md`](docs/plan.md); work is tracked in the GitHub issues.

## Backend (`backend/`)

Python 3.11+, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL.

```bash
docker compose up -d postgres            # local database
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
alembic upgrade head                     # create the schema
python -m app.seed                       # demo clinic data; prints generated staff logins once
uvicorn app.main:create_app --factory --reload
```

### Tests

```bash
cd backend
pytest                                   # SQLite, no services needed
CLINIC_TEST_PG_URL=postgresql+psycopg://clinic:clinic@localhost:5432/clinic pytest   # also runs migrations on PostgreSQL
```

Point `CLINIC_TEST_PG_URL` at a throwaway database: the migration tests drop and recreate its tables.

### Authentication

- **Patients:** phone number plus OTP (`POST /auth/otp/request`, `POST /auth/otp/verify`). 3 codes per phone and 10 per IP per hour. 30-minute idle timeout, 12-hour hard cap.
- **Staff, admin, privacy officer:** email, password and a TOTP code, all required (`POST /auth/staff/login`). Lockout after 5 failures, 30-minute idle timeout, every login audited.
- **Roles:** staff are limited to one branch; admins get configuration data only and no patient-level data; the privacy officer has no standing access (break-glass access comes in issue #5).
- OTP codes are sent through an SMS provider interface. The dev `console` provider prints to stdout. Production needs a DLT-approved provider (issue #15).
