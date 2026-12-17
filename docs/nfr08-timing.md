# NFR-08 timing harness

NFR-08 (`docs/plan.md`, Appendix A): a patient completes a booking, a reschedule and a cancel in
chat, each in **under 2 minutes**. The clock starts at the **first patient message** and stops at
the **confirmed result** (the Confirm press succeeds). The patient's typing time is **not** counted.

The real number needs a live run on the production model (plan D56, decided 2026-12-17:
NVIDIA-hosted `minimaxai/minimax-m3.1-flash`) through a live driver, which does not exist yet. So
the harness runs fully on the scripted model in CI, and a live run later reuses the same timer and
prints the same report.

## Run the scripted harness

From `assistant/` (no database, no key, no network):

```bash
.venv/bin/python -m pytest tests/test_nfr08.py -q -s   # the checks, and the report with -s
.venv/bin/python -m tests.nfr08_scripted               # just the report; exit 1 on a failure
NFR08_REPORT=/tmp/nfr08.txt .venv/bin/python -m pytest tests/test_nfr08.py -q   # keep the report
```

The report:

```
NFR-08 report (model=scripted, target < 120s, typing time excluded)
journey      turns clicks  elapsed_s  typing_excl_s  verdict
booking          2      1      0.002            9.8  PASS
reschedule       2      1      0.002            6.6  PASS
cancel           1      1      0.001            1.8  PASS
overall: PASS
```

It holds counts and timings only: no message text, names or phone numbers.

## What it checks

- **Simulated patient** (`assistant/tests/nfr08_scripted.py`): one script per journey, run against
  the real turn runtime with a scripted model and the stub backend. Booking: ask, "the first one",
  Confirm. Reschedule: ask, "the first one", Confirm. Cancel: ask, Confirm.
- **Budget**: at most 2 typed messages and 1 click for booking and reschedule, 1 message and 1
  click for cancel. Confirm is the only click; times are chosen by typing.
- **Timer** (`assistant/assistant/nfr08.py`, `JourneyTimer`): adds up only the timed steps, from a
  message being sent to its reply being complete, and from a Confirm press to its result. The gaps
  between steps (typing, reading) are never added. Typing is reported in its own column.
- A journey fails if it is not confirmed, goes over its turn or click budget, or takes 120 s or more.

## Reuse it for a live run

`run_journey(journey, driver, pause=...)` takes any `Driver` with `send(message)` and
`confirm(pending_id)`. A live driver calls the real assistant turn endpoint and the Confirm
endpoint. Pass `pause=time.sleep` so the simulated patient waits out its typing time **outside**
the timer, then print `format_report(results, model="live")`. Only the `model=` label differs
from the scripted report.

## Limits

- Scripted timings measure the harness and the backend logic only, not model latency. They are
  milliseconds. The pass or fail that matters for the launch gate is the live run.
- The reschedule and cancel journeys run on the stub backend. The real backend still marks those
  two agents unavailable in the assistant, so a live run of them waits on that wiring.
