# Clinic Appointment Platform

A two-branch, 24-hour clinic in India. Patients use one chatbot to book, reschedule and cancel; an orchestrator agent delegates to Booking, Reschedule, Cancellation and FAQ agents; staff and admins use portals. Human handoff is a shared mechanism, not an agent.

`docs/plan.md` is the source of truth. Its Appendix A holds the test cases (IDs like `BKG-05`). Read the relevant section before starting a ticket.

## Workflow

- Work on one GitHub issue at a time, and only one labelled `ready-for-agent` with no unfinished blockers.
- Use a new branch per issue. Write the failing test first, then the code. Run the tests before opening a pull request that closes the issue.
- Never merge a pull request and never push code to `main`. The owner reviews and merges.
- Each issue names the Appendix A test IDs it must pass. Do not finish without them passing.
- Do not change a decision in `docs/plan.md`. If a decision looks wrong or is missing, stop and ask. Decisions are recorded in section 17.
- Keep changes small. No unrelated refactors, and no new frameworks or services.
- Write `Closes #N` in the pull request description when the pull request finishes a ticket, and `Part of #N` when it does not. GitHub closes the ticket only on `Closes`.
- Confirm every check on the pull request page is green before calling the pull request ready.
- Run at most two workers at once, on tickets that do not share files.

## Architecture rules (do not break)

- The backend is the source of truth for appointments, availability, prices and policies. Business rules live only in the backend, never in prompts and never copied between agents.
- Agents never touch the database. They call approved backend tools through the tool executor, which enforces the per-agent allowlist in plan section 7.1. Adding a tool to an agent means changing that table, a review, and a permission test.
- Only the backend changes an appointment, and only after the patient presses Confirm. Confirm and discard endpoints are in no agent's tool list.
- Writes accept only server-issued slot tokens and IDs from the current session. The identity comes from the server session; no tool argument or brief names a patient.
- Anonymous sessions reach only the orchestrator and the FAQ Agent.
- Postgres is authoritative for holds and pending actions. Redis is a disposable cache.
- The urgent-symptom pre-screen runs on every message before the orchestrator, and emergency guidance always shows.
- The assistant never gives medical advice.
- Store timestamps in UTC and show them in the branch timezone. The overnight shift runs 22:00 to 06:00, so always state the full date.

## Privacy and security

- No real patient data, phone numbers, API keys or SMS credentials in the repo, tests, fixtures or logs. Use seed data and the fake SMS provider.
- Names and phone numbers are never sent to the model; use profile labels such as "Profile 1 (child)".
- No message bodies or health details in logs. `agent_runs` holds metadata only.
- Secrets live in environment variables. Commit `.env.example` only.

## Testing

- Test at three seams: the backend HTTP API, the assistant turn endpoint (scripted model for logic; real-model evals run separately), and the urgent pre-screen. Keep browser tests to a thin Playwright check.
- Backend tests run against real PostgreSQL, because the double-booking guarantee depends on its exclusion constraints.
- Use a controllable clock and the fake SMS provider. Never wait in real time.

## Stack

Python 3.11+, FastAPI, PostgreSQL, Redis, Celery, the Anthropic Messages API, and Vite with React and Tailwind. English only.

## Commands

Run from `backend/` after `docker compose up -d db redis` (see `README.md`):

- Install: `pip install -e '.[dev]'`
- Migrate and seed: `alembic upgrade head`, then `python -m seed.load`
- Run the backend: `uvicorn app.main:app_factory --factory --reload`
- Run the tests (real PostgreSQL and Redis): `pytest`
- Lint: `ruff check . && ruff format --check .`

Run from `frontend/` (Node 22+; the unified app for patients, staff and admins, which proxies to a backend on port 8000):

- Install: `npm ci`
- Run the dev server: `npm run dev`
- Build: `npm run build`
- Browser check (thin Playwright, backend stubbed): `npx playwright install chromium`, then `npm run test:e2e`

## Agent skills

### Issue tracker

GitHub Issues on goutham1811/Clinic-appionment, via the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary: needs-triage, needs-info, ready-for-agent, ready-for-human, wontfix. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and `docs/adr/` at the repo root. See `docs/agents/domain.md`.
