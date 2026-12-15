# Load test

`backend/load_test.py` drives the real backend with many simulated patients at once and checks
the latency and error budgets (NFR-16 in `docs/plan.md`). It also re-proves that two patients
cannot hold or book the same slot. It follows the pattern of `backend/e2e_server.py`: the real
FastAPI app on a free port, with the scripted model, the fake SMS provider and a fake clock.
Nothing calls a real model or SMS service, so a run costs nothing.

## Run it

From `backend/`, after `docker compose up -d db redis` (see `running-locally.md`):

```bash
python load_test.py                      # 60 patients, the placeholder peak
python load_test.py --users 5            # a quick smoke run
python load_test.py --users 200          # a heavier run
python load_test.py --users 100 --json /tmp/load.json
```

The exit code is 0 only if the p95 and error-rate targets and every correctness check pass, whatever `--users` is, so it can gate a
script. A run with 60 patients takes about 20 seconds.

## What it does

The script builds a scratch database, `clinic_load`, with a clinic of one branch, one service and
seven doctors, then runs three phases. In each phase every patient is its own thread with its own
session and HTTP client.

| Phase | What each patient does |
|---|---|
| `reads` | Reads availability several times (`--reads`, default 3). |
| `booking_mix` | 70% book through the API (one in seven of those discards the hold instead of confirming). 20% book through the assistant (`/assistant/turn`), then confirm the pending action. 10% only chat. Each patient wants a different time, so any refusal is a real failure. |
| `contention` | In each of `--contention-rounds` rounds (default 3), `--contenders` patients (default `--users`) each get their own token for the same slot, then all post `/holds` at the same moment. Exactly one must get 201 and the rest 409. The winner confirms, and every late hold must then be 409. |

After the run it checks the database: no overlapping appointments, no slot with more than one live
hold, no account with more than one live hold, and one appointment per confirmation.

## Targets

These are placeholders. Change them with flags once the real peak is known.

| Flag | Default | Meaning |
|---|---|---|
| `--peak-per-hour` | 60 | Expected peak patients per hour. Informational only: it is printed and never changes the exit code. |
| `--users` | the peak | Patients active at once in each phase. The default has a whole hour's patients arrive together, which is far harsher than a real hour. |
| `--p95-seconds` | 5.0 | p95 response time over all requests must be below this. |
| `--max-error-rate` | 0.01 | Share of requests that may fail. |

A request counts as an error when it returns a status the scenario did not expect, or fails to
connect. A 409 on a contended hold is expected and is not an error.

## Notes

- It needs real PostgreSQL and Redis, like the tests. Redis uses database 13.
- It drops and rebuilds the schema of the scratch database on every run. It refuses to touch a
  database whose name does not contain `load`. Override with `LOAD_DATABASE_URL` and
  `LOAD_REDIS_URL`.
- The clock is fixed, so no hold lapses and nothing waits in real time.
- The patients are synthetic. The report prints counts and timings only: no tokens, phone numbers
  or message text.
- The scripted model answers instantly, so this measures the backend, not model latency. Model
  latency is measured by the real-model evals.
- Latency depends on the machine. Run on hardware like production before trusting the figures.

## What a first run showed

On a development machine, the default 60 patients passed with p95 under 1 second and no errors,
and every contention round had exactly one winner. With `--users 200` (200 patients all active in
the same instant) the run failed: the backend's database connection pool (5 connections, 10
overflow, 30 second wait) ran out, and many requests timed out. Contention still held: one winner
per round, no double booking. Treat that as an input to capacity planning, not a bug in the test.
Nothing was changed in the backend for this slice.
