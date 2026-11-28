# Agents: spike thresholds, how they are measured, and the recorded result

The design is in `docs/plan.md` (sections 4 and 8). This file holds what the Phase 3 spike
(issue #42) adds: the pass thresholds, how the code measures them, and the result and decision.

## Spike pass thresholds (plan 8.8, D14)

| Test | Threshold |
|---|---|
| NFR-01 routing | At least 95% correct on the 100-message labelled set |
| NFR-02 latency | Orchestrator hop adds at most 1.5 s at p50 and 3 s at p95 |
| NFR-03 tokens | At most 1.8 times a single-agent baseline per turn |
| NFR-04 decision | Missing any threshold means folding FAQ and Cancellation into the orchestrator |

## How the spike measures

Code: `assistant/assistant/spike.py`. Cases: `evals/cases/routing/spike-100.jsonl`.

- **Routing.** The orchestrator runs alone, one model call per message, and specialists are
  not run. Its route is its first tool call: `delegate` to an agent, `create_handoff`, or no
  tool (`reply`: greeting, out of scope, a clarifying question, or the OTP ask for an
  anonymous session). The set has 100 invented messages: 18 booking, 12 reschedule, 12
  cancellation, 16 FAQ, 14 handoff and 28 reply. 16 are anonymous and 10 depend on task
  state (sticky routing). A failed model call counts as a miss.
- **Latency.** Added latency is, per paired turn, the model time of the orchestrator design
  minus the model time of the single-agent baseline. p50 and p95 of that difference use the
  nearest-rank method over the paired turns and are what the thresholds gate. The report also
  prints the orchestrator's own model calls (routing call plus final reply) as information
  only. Stub backend time is zero, so only model time counts.
- **Tokens.** Total tokens (input, output, cache read and write) over every model call in a
  turn, summed over the paired turns, divided by the same sum for the baseline.
- **Paired turns.** Three booking conversations (8 turns) run through both designs, several
  times (`--repeats`, default 3). The baseline is one agent with the Booking tools and the
  whole chat history. It carries only the booking skill, so the ratio is conservative: a real
  single agent would also carry the other flows' prompts and tools.
- **Decision.** Any threshold missed gives "Fold FAQ and Cancellation into the orchestrator:
  GO". All met gives "NO-GO" (keep the separate agents). A threshold not measured is never
  reported as passed, and with no miss the decision stays "NOT DECIDED".

Run it with `ANTHROPIC_API_KEY` set (it spends money and never runs in CI):

```bash
cd assistant && python -m assistant.spike --out /tmp/spike-results
```

Defaults: model `claude-sonnet-5-5` (plan 5: Sonnet-class), `--thinking between_tools` (no
extended thinking, for both designs). Use `--thinking off` for a model that does not take it.
`--routing-only` skips latency and tokens. With 8 turns and 3 repeats, p95 rests on 24 samples;
raise `--repeats` for a firmer p95.

## What the spike built, and what it leaves out

Built: the tool executor with the section 7.1 allowlists (checked against the plan table by a
test) and the anonymous rule; slot-token provenance and the one-hold limit in the stub backend;
the delegation brief and result schemas with fencing; server-held task state with sticky
routing; the orchestrator; the Booking Agent; the single-agent baseline.

Left out, for later slices: the Reschedule, Cancellation and FAQ agents (the orchestrator gets a
canned result from them); the real backend (the stub has canned, invented data and none of the
real availability, pricing or policy rules); memory; streaming; PII
redaction; model timeouts and the patient-facing error path; alerts on executor rejections
(they are logged). `submit_result` is the runner's own result channel, not a backend tool, so
it is not in the allowlist table. The result has no `task_state_update`: the server derives
task state, and `ui` and `pending_action` are filled in by the server, never by a model.

## Recorded result

**Status: NOT DECIDED. The real-model run has not happened.** The environment that built the
spike had no Anthropic credentials, so none of the three numbers has been measured. The
harness and its scripted-model tests pass; the plumbing was exercised end to end against a
local fake server, whose numbers mean nothing and are not recorded here.

| Check | Test | Threshold | Measured | Result |
|---|---|---|---|---|
| Routing accuracy | NFR-01 | >= 95% | not measured | not measured |
| Added latency vs single agent, p50 | NFR-02 | <= 1.5 s | not measured | not measured |
| Added latency vs single agent, p95 | NFR-02 | <= 3 s | not measured | not measured |
| Tokens per turn vs single agent | NFR-03 | <= 1.8x | not measured | not measured |

Fold FAQ and Cancellation into the orchestrator: **NOT DECIDED.**

To close this out, run the command above with a key, paste its table over this one, replace the
decision line with the one it prints, and say which thresholds were missed and what the schedule
re-estimate is (NFR-04). Do it before the FAQ and Cancellation slices start. The fold fallback
needs no backend or UI change (plan 4.6).

## Urgent pre-screen (issue #41, plan 8.2, D42, D50)

Code: `assistant/assistant/prescreen/`. It runs before the orchestrator on every message, whoever
sent it (anonymous, handoff open). `screened_turn` is the one door to the orchestrator.

- **Stage 1** (`keywords.py`): local keyword and regex rules, English plus Hinglish, tolerant of
  typos and extra words, tuned for recall. A hit names the rule, never the text. It never calls
  the classifier, so an outage cannot touch it.
- **Stage 2** (`classifier.py`): a small-model yes/no behind the `UrgencyClassifier` interface
  (`ModelClassifier` over the `Model` seam; `ScriptedClassifier` in tests, no live calls). It is
  skipped for a message that is clearly a booking utterance: short, a booking cue, and
  only known scheduling words (an allowlist). Any unrecognised word sends it to the classifier.
- **Timeout and breaker** (`screen.py`, `breaker.py`): a call over 2 s is abandoned and counts as
  a failure. Three consecutive failures open the breaker for 60 s; then one probe call decides.
  Defaults come from `PRESCREEN_CLASSIFIER_TIMEOUT_S`, `PRESCREEN_BREAKER_FAILURES` and
  `PRESCREEN_BREAKER_OPEN_S`.
- **Fail safe** (`guidance.py`): on a timeout, error or open breaker the message is *unscreened*.
  The patient sees the full emergency card on the session's first unscreened message and a
  one-line reminder after; routing continues; no ticket and no thread lock. A keyword hit always
  shows the full card.
- **Outage record** (`outage.py`): an outage opens at the first failure (one alert) and closes at
  the next success. Each unscreened message is listed with a hashed session id, a time and the
  card shown, never the text. `OutageLog.summary` gives the count and duration for the dashboard.
  It is held in memory; persisting it and the dashboard belong to the monitoring slice.

Out of scope here: the urgent flow itself (ticket, releasing holds, the anonymous counter),
the anonymous cap and the clinician-reviewed set with the 99% recall gate (URG-01).

### Measuring it

`python -m assistant.prescreen.report` runs the draft labelled set
(`evals/cases/urgent/draft-set.jsonl`: invented messages, not clinician-reviewed) and prints
recall, false positives and per-message latency. `--live` also runs the real classifier (needs
`ANTHROPIC_API_KEY`, spends money, never runs in CI).

Recorded offline run (stage 1 plus the scripted classifier; 91 messages, one local machine):

| Measure | Result |
|---|---|
| Stage 1 recall on the cases stage 1 should catch | 100% (43/43) |
| Stage 1 false positives on non-urgent messages | 0 of 35 |
| Latency per message, local only | p50 about 1.8 ms, p95 about 4.7 ms |
| Recall with the real classifier; classifier latency | not measured: no Anthropic credentials here |
