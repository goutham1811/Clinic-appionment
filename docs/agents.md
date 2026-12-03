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
Routing confusion matrix, 100 labelled messages (rows are the expected route, columns the route
the orchestrator chose; `·` is zero):

| expected \ chosen | booking | cancellation | faq | handoff | reply | reschedule | total | accuracy |
|---|---|---|---|---|---|---|---|---|
| booking | 18 | · | · | · | · | · | 18 | 18/18 = 100% |
| cancellation | · | 12 | · | · | · | · | 12 | 12/12 = 100% |
| faq | · | · | 16 | · | · | · | 16 | 16/16 = 100% |
| handoff | · | · | · | 14 | · | · | 14 | 14/14 = 100% |
| reply | · | · | · | · | 28 | · | 28 | 28/28 = 100% |
| reschedule | · | · | · | · | 5 | 7 | 12 | 7/12 = 58% |

The five misses, all reschedule routed to `reply`: r021 "Can I change my appointment to next
week?", r025 "Postpone my check-up by a few days", r026 "Can I swap my Saturday appointment for
Sunday?", r028 "Need to move my son's appointment to a different day", r030 "the one on Tuesday"
(Reschedule already active). Nothing was routed to a wrong agent: the one error pattern is the
orchestrator answering a reschedule request itself.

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
- **Failed turns.** A model call that still fails after its retries is a failure, never a
  missing row. In routing it is a miss. In a paired turn, that turn and the later turns of its
  conversation (which cannot run) each count as an unbounded delay in the latency percentiles,
  so they can only push p50 and p95 up. The report prints how many turns failed. Token ratio is
  over the completed turns. The tool executor lets a failed model call out of a specialist
  instead of turning it into a tool error, so a failure inside the Booking Agent is counted too.
- **Decision.** Any threshold missed gives "Fold FAQ and Cancellation into the orchestrator:
  GO". All met gives "NO-GO" (keep the separate agents). A threshold not measured is never
  reported as passed, and with no miss the decision stays "NOT DECIDED".

Run it with `ANTHROPIC_API_KEY` set (it spends money and never runs in CI):

```bash
cd assistant && python -m assistant.spike --out /tmp/spike-results
```

Defaults: `--provider anthropic`, model `claude-sonnet-5-5` (plan 5: Sonnet-class),
`--thinking between_tools` (no extended thinking, for both designs). Use `--thinking off` for a
model that does not take it. `--routing-only` skips latency and tokens. With 8 turns and 3
repeats, p95 rests on 24 samples; raise `--repeats` for a firmer p95.

### Running on Gemini (provisional)

The captain chose to run the spike on the Gemini API with a Google AI Studio free key, because no
Anthropic key is available yet. The adapter is `assistant/assistant/gemini.py`, behind the same
`Model` seam; the Anthropic path is unchanged.

1. **Set the key in your own terminal, never in the assistant session.** Do not paste it into a
   chat, a ticket, a file in the repository or a command line (shell history keeps those). Either
   export it in the terminal you will run the spike from:

   ```bash
   read -rs GEMINI_API_KEY && export GEMINI_API_KEY   # type the key, press Enter; nothing echoes
   ```

   or store it once in a private file the spike reads when the variable is unset:

   ```bash
   mkdir -p ~/.config/clinic-spike && chmod 700 ~/.config/clinic-spike
   ( umask 077; read -rs k && printf '%s\n' "$k" > ~/.config/clinic-spike/gemini_api_key )
   ```

   Without a key the spike stops and says where to put one. An empty or blank key (variable or
   file) counts as no key, and a key file that group or others can read is refused until you run
   `chmod 600` on it; both are refused before any request is sent. The key is never printed, logged,
   written to `report.md` or `results.json`, or put in an error message; it is scrubbed from
   every message the adapter raises.
2. **Install the optional SDK and run:**

   ```bash
   cd assistant && pip install -e '.[gemini]'
   python -m assistant.spike --provider gemini --out /tmp/spike-results
   ```

   The model is `--model`, else `ASSISTANT_MODEL`, else `gemini-3.8-flash` (a current free-tier
   Flash model). If the free daily quota runs out, a lighter model such as
   `gemini-3.5-flash-lite` can finish the run. Gemini runs with the model's own thinking default
   for both designs; `--thinking` applies to Anthropic only.
3. **Synthetic messages only.** The run sends only the 100 bundled routing messages and the
   three bundled booking conversations. There is no option to read other text, and there must
   never be one: on the free tier Google may use prompts and replies to improve its products, so
   real patient data, names, phone numbers or health details must never reach it.
4. **One request at a time, with retries.** The adapter refuses a second request while one is in
   flight. It retries only HTTP 429, temporary 5xx (500, 502, 503, 504) and, on the Groq adapter, a
   connection that dropped before any reply, at most 5 attempts, waiting the longer of an exponential backoff (1 s, 2 s, 4 s, ...) and the retry delay the
   server asks for. A per-day quota is not retried (waiting cannot clear it), and neither is a
   server delay over 120 s. The time spent waiting is recorded as `backoff_s` and is **not**
   part of any latency figure. A call that still fails is counted as a failure (see "Failed
   turns" above). Free-tier limits are small, so expect the run to take a while.
   **Request timeout.** Every request has a timeout, 60 s by default (`--request-timeout-s`;
   it is the google-genai SDK's `HttpOptions.timeout`, which takes milliseconds). A request that
   times out counts as a failed attempt and is retried like a temporary 5xx: the same bounded
   attempts and growing delays. Its time is recorded as `timeout_wait_s`, separately from
   `backoff_s`, and is in no latency figure. A turn whose attempts all time out is a failure
   against NFR-01 to NFR-04, never dropped, and the run goes on with the next turn.
   **Overall limit.** `--max-minutes` (default 45) caps the whole run, checked before every
   request. The time left shortens a request's timeout, and a retry wait that would outlast it is
   not slept. When the limit is reached the run stops cleanly, writes a partial `report.md` and
   `results.json` (`"partial": true`, exact counts, no fold decision), says why on stderr and
   exits with status 3.
   **Before and during the run.** Before the first request it prints the model and the expected
   number of requests (an estimate: 100 routing messages plus 4 calls for each of the 24 paired
   turns, so about 196, and at most five times that if every request retried; a turn that needs
   more rounds sends more). Then it prints a `[progress]` line to stderr after every 10 routing
   cases and after every paired turn: position (n of total), failed turns so far, timed-out
   attempts so far and elapsed seconds. It holds no message text and never the key.
   **Counts.** The report notes and `results.json` (`counts`) carry requests (retries included),
   retries, failed turns, timed-out attempts (`timeouts`), turns that failed because they timed
   out (`timed_out_turns`), `timeout_wait_s` and `backoff_s`; each routing row also has
   `timeouts` and `timed_out`.
5. **The result is PROVISIONAL.** A Gemini run measures a free-tier model, not the production
   one, so its report starts with a PROVISIONAL banner, its decision line reads
   "Fold FAQ and Cancellation into the orchestrator: PROVISIONAL GO / NO-GO / NOT DECIDED", and
   `results.json` has `"provisional": true`. Record it in the table below with that label. It
   does not settle NFR-04 until the same command is re-run on the production model:

   ```bash
   cd assistant && python -m assistant.spike --provider anthropic --model claude-sonnet-5-5 --out /tmp/spike-results
   ```

   (with `ANTHROPIC_API_KEY` set in your own terminal). The report prints this command too.

### Running on Groq (provisional, issue #91)

An OpenAI-compatible adapter for a Groq free account, for when the Gemini quota is the limit.
It changes nothing for the Anthropic or Gemini providers.

```bash
cd assistant && pip install -e '.[groq]'            # the optional openai SDK
python -m assistant.spike --provider groq --check    # the first call: tiny prompt, one trivial tool
python -m assistant.spike --provider groq --measure  # live: real tokens per call, saved
python -m assistant.spike --provider groq --phase routing   # routing first; its report is final
python -m assistant.spike --provider groq --phase paired    # then the paired turns
python -m assistant.spike --provider groq            # or both in order; repeat on each later day
```

- **Key.** `GROQ_API_KEY`, else the file `~/.config/clinic-spike/groq_api_key` (mode 600, one
  token). It is never printed, logged or written to the report or the checkpoint.
- **Model.** Pinned to `openai/gpt-oss-120b` with low reasoning effort; `--model` or
  `ASSISTANT_MODEL` overrides it. Same per-request timeout, 5 attempts and `--max-minutes` limit
  as Gemini, and strictly one request in flight.
- **Account limits** (free tier): 30 requests/min, 1,000/day, 8,000 tokens/min, 200,000/day. The
  adapter refuses to send any request estimated over 6,000 tokens and names the prompt or tool
  set; the run also measures the routing and single-agent prompts before starting and refuses
  with exit 2 if one is too large. It paces itself with the `x-ratelimit-*` headers (requests
  headers are per day, token headers per minute) and its own 28-per-minute window.
- **Daily batches.** `--daily-token-budget` (default 160000) and `--daily-request-budget`
  (default 800) keep a day under the limits. Before the run it prints the model, the expected
  requests and tokens, the days that is against 200,000 a day, the tokens per call it assumed
  (measured, from the measure file, or estimated from the prompt sizes) and the per-batch plan.
- **Phases.** `--phase routing` runs only the 100 routing messages (orchestrator prompts only)
  and writes `routing-report.md` (accuracy only; no latency or tokens) and an accuracy line
  before anything else; `--phase paired` runs the paired turns; the default `all` does routing
  first, writes that report, then the paired turns. `--routing-only` means `--phase routing`.
  Phases share one checkpoint. `--repeats` defaults to 1 on Groq (3 on other providers).
- **Stable prefix.** Each request is sent with the tools first, then the system prompt, then the
  conversation, tool keys sorted, so two requests share a byte-identical prefix until the
  conversation differs. Nothing that changes between turns (date, session) goes in the system
  prompt: the runtime puts it in the user message. Whether Groq discounts a repeated prefix is
  unconfirmed; `--measure` checks it.
- **`--measure`** (live, run by someone with a key). Sends the same small request twice and
  prints each call's prompt tokens, cached tokens and the `x-ratelimit-remaining-tokens` and
  `-requests` values before and after, then measures one routing message and one paired turn and
  prints "Measured tokens per call". It saves those two numbers (numbers only) to
  `--measure-file` (default `measure.json` in `--state-dir`), which the next plan print uses. A
  file for another model is refused. On failure it exits 1 and saves nothing.
- **Stopping and resuming.** A budget stop or a daily-quota 429 ends the run cleanly with
  **exit code 4**, a message with the units left and when the quota resets, and no retry; it is
  not a failure or a timeout. A unit cut short is discarded and runs again. Progress is kept in
  `--state-dir` (default `~/.local/state/clinic-spike/groq`; a directory inside the repository is
  refused), written atomically, holding ids and counts only. Run the same command again to
  resume: finished units are skipped, and the final report merges every day and its counts. The
  checkpoint belongs to one provider and model; change the model and it asks for a new
  directory. Phases and `--repeats` can change between runs: more repeats only add units.
- **Unverified.** Groq's 429 body for the daily quotas is not documented, so a daily quota is
  recognised by a tolerant match on the message ("tokens per day", "TPD", "requests per day",
  "RPD"). If it is not recognised the 429 is retried within the normal bound and then fails,
  and the checkpoint still lets the run resume. Confirm the wording on the first real
  quota hit.
- **PROVISIONAL.** As with Gemini, the report, decision line and `results.json` are labelled
  provisional; the production model must be re-run before NFR-04 is settled.

## What the spike built, and what it leaves out

Built: the tool executor with the section 7.1 allowlists (checked against the plan table by a
test) and the anonymous rule; slot-token provenance and the one-hold limit in the stub backend;
the delegation brief and result schemas with fencing; server-held task state with sticky
routing; the orchestrator; the Booking Agent; the single-agent baseline.

Left out, for later slices: the Reschedule, Cancellation and FAQ agents (the orchestrator gets a
canned result from them); the real backend (the stub has canned, invented data and none of the
real availability, pricing or policy rules); memory; streaming; PII
redaction; the patient-facing model timeout and error path (the spike only times out its own Gemini requests); alerts on executor rejections
(they are logged). `submit_result` is the runner's own result channel, not a backend tool, so
it is not in the allowlist table. The result has no `task_state_update`: the server derives
task state, and `ui` and `pending_action` are filled in by the server, never by a model.

## Recorded result

**Status: PROVISIONAL (Groq free tier, `openai/gpt-oss-120b`, not the production model). Run on
2026-12-03. NFR-04 is NOT settled.** Re-run on the production model before the FAQ and
Cancellation slices (#44, #46) start. Run on the Groq free tier because no Anthropic key was
available; see "Running on Groq". Only the bundled synthetic cases were sent, one request at a
time, with low reasoning effort for both designs and `--repeats 1`.

| Check | Test | Threshold | Measured (PROVISIONAL) | Result |
|---|---|---|---|---|
| Routing accuracy | NFR-01 | >= 95% | 95.0% (95 of 100) | pass, with no margin |
| Added latency vs single agent, p50 | NFR-02 | <= 1.5 s | 2.00 s | miss |
| Added latency vs single agent, p95 | NFR-02 | <= 3 s | unbounded (failed turns) | miss |
| Tokens per turn vs single agent | NFR-03 | <= 1.8x | 1.12x | pass |

Fold FAQ and Cancellation into the orchestrator: **PROVISIONAL GO.** Latency missed at p50 and
p95 (NFR-02), which under NFR-04 means folding.

How far to trust each number:

- **Routing.** 95 of 100 correct. All 5 misses are reschedule messages that the orchestrator
  answered itself (route `reply`) instead of delegating: r021, r025, r026, r028 and r030 (the
  sticky-routing case "the one on Tuesday", with Reschedule already active). Booking,
  Cancellation, FAQ, handoff and reply routed 100% (18, 12, 16, 14, 28). One more miss would
  have failed the threshold.
- **Latency.** Only 4 of the 8 paired turns completed and 4 failed: 2 model calls failed (scenario
  0 turn 0 and scenario 1 turn 1), and the 2 later turns of those conversations could not run.
  Each failed turn counts as an unbounded delay, so p95 is a miss by construction and p50 rests
  on 4 samples against 4 unbounded ones. The orchestrator's own model calls were p50 0.80 s and
  p95 1.20 s (information only). Neither failure was a timeout and neither was retried; the
  exception text was not recorded, so the cause of those two is inferred, not proven (see below). This latency result is
  weak evidence, not a measurement of the design.
- **Tokens.** 1.12x over the 4 completed pairs (11,566 against 10,305 tokens), far under 1.8x.
  The baseline carries only the booking skill, so the ratio is conservative (see "How the spike
  measures").

Counts: 130 requests (100 routing, 30 in paired turns), 0 retries, 0 timed-out attempts, 4 failed
turns, 0 failed routing calls. 136,593 tokens in one day, inside the 160,000 daily budget. Rate-limit
waits of 514.9 s were recorded separately and excluded from latency. Measured tokens per call:
1,064 for a routing call and 1,422 for a paired-turn call. The two small identical requests in
`--measure` showed no cached tokens, but a later diagnostic saw `cached_tokens` of 256 to 1,024 on
paired-turn calls, so the API does report a repeated-prefix discount; the token counts above are
what was billed against the limits and already include it.

Why the two paired calls failed (diagnostic, 2 turns, about 10,000 tokens, one request at a time).
The saved results kept only the exception type, so the original error text is gone. The diagnostic
reproduced the same kind of failure: 1 call in about 19 failed with the SDK's `APIConnectionError`,
with no HTTP status and no Groq error body. That is a connection failing in transit, not Groq
rejecting the request (no 400, no `tool_use_failed`), and not a request our code built wrongly:
the same request succeeded on the next try. It became a failed turn because the adapter treats an
error with no status that is not a timeout as not retryable, so it made no retry. The two original
failures fit this (0 retries, not timeouts), but that match is inferred. Re-running only the
failed conversations after retrying connection errors is the way to find out.

Reasoning effort: the requests sent `reasoning_effort: low` and `include_reasoning: false`
(in `extra_body`) with a 1,024-token output cap. The API reports
`completion_tokens_details.reasoning_tokens`: 5 to 55 per call in the diagnostic (about 25 on
average) out of 24 to 145 completion tokens, so reasoning is a small part of the 1,064 to 1,422
tokens per call.

Schedule re-estimate (NFR-04): none is made from a provisional result. The fold fallback needs
no backend or UI change (plan 4.6); it removes the FAQ and Cancellation agents and their slices
and puts their flows in the orchestrator.

To make this final, re-run on the production model with `ANTHROPIC_API_KEY` set in your own
terminal, and replace this section with its output:

```bash
cd assistant && python -m assistant.spike --provider anthropic --model claude-sonnet-5-5 --out /tmp/spike-results
```

A re-run should also use `--repeats 3` (the default) for a firmer p95, and record why any turn
fails.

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
