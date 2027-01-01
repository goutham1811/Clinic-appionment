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
   does not settle NFR-04 until the spike is re-run on the production model (plan D56:
   NVIDIA-hosted `minimaxai/minimax-m3.1-flash`; see "Production model" under "Recorded result").
   The model is chosen by configuration; this command measures the paid Anthropic model instead:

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
  Phases share one checkpoint. `--repeats` defaults to 1 on Groq and NVIDIA (3 on other providers).
- **Stable prefix.** Each request is sent with the tools first, then the system prompt, then the
  conversation, tool keys sorted, so two requests share a byte-identical prefix until the
  conversation differs. Nothing that changes between turns (date, session) goes in the system
  prompt: the runtime puts it in the user message. Groq reports `cached_tokens` and counts the
  repeated prefix (256 to 1,024 cached tokens on paired-turn calls in the 2026-12-04 diagnostic); an earlier version of this
  text said no discount was seen, and that was wrong. `--measure` prints the numbers.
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
real availability, pricing or policy rules); streaming; the patient-facing model timeout and error path (the spike only times out its own Gemini requests); alerts on executor rejections
(they are logged). `submit_result` is the runner's own result channel, not a backend tool, so
it is not in the allowlist table. The result has no `task_state_update`: the server derives
task state, and `ui` and `pending_action` are filled in by the server, never by a model.

## Recorded result

**Production model (plan D56, decided 2026-12-17).** The owner chose NVIDIA-hosted MiniMax as the
production model: `minimaxai/minimax-m3.1-flash` through `--provider nvidia` (the default in
`assistant/assistant/nvidia.py`), for the orchestrator, the specialists and the urgent classifier.
This closes the model choice that #42 left open. The `Model` seam (`assistant/assistant/model.py`)
stays provider-agnostic: the provider and model are configuration (`--provider`, `--model`,
`ASSISTANT_MODEL`), so a later switch needs no code change. What this does not change:

- The figures below are still not a launch result. The 2026-12-15 NVIDIA run measured this model,
  but on NVIDIA's free endpoint with synthetic cases only, and it is labelled PROVISIONAL. NFR-02
  latency was missed on it (p50 26.12 s, p95 64.41 s). NFR-04 is not settled; the owner records
  that decision.
- D55 still binds: the free endpoint never receives real patient text, and the production model
  receives none until the provider's terms and data handling are confirmed and the owner approves
  any charge. That item is open. No spend without the owner's explicit approval.
- Launch readiness (issue #56) still needs the live launch gates validated, the clinician-reviewed
  urgent set (#24) passing 99% recall, the safety, permission, injection, routing and core-flow
  requirements met, and the clinic team's accessibility review; see `docs/launch-gates.md`.

The entries below are kept as recorded; where they say the production model is not chosen or that
#42 stays open, D56 has since closed that choice.

**Status: PROVISIONAL (Groq free tier, `openai/gpt-oss-120b`, not the production model). Two runs:
the original run (2026-12-03) completed 4 of 8 paired turns, and the re-run (2026-12-04, scenarios 0
and 1 only, from the merged connection-retry fix) brings the total to 6 of 8 completed. NFR-04 is NOT settled.** Re-run on the production model is still needed. The FAQ and Cancellation slices (#44, #46) were meant to wait for
it, but they have merged: they proceeded on this provisional result, and the fold stays unapplied. Run on the Groq free tier because no Anthropic key was
available; see "Running on Groq". Only the bundled synthetic cases were sent, one request at a
time, with low reasoning effort for both designs and `--repeats 1`.

**Re-run on 2026-12-15 (PROVISIONAL, stand-in model, partial).** Issue #42 was continued on the
Groq free tier (`openai/gpt-oss-120b`, low reasoning effort), with the current orchestrator prompt
(including the #46 line) and the documented runner (`--provider groq --phase all --repeats 3`).
The free daily quota ran out after the first routing pass, so this run is partial:

- **Routing, pass 1: 95.0% (95 of 100), 0 failed calls.** This sits on the NFR-01 gate (>= 95.0%)
  with no margin. The 14 Dec re-measures of the same prompt were 89.0% (89 of 100) twice, so the
  run-to-run spread on this model is about 6 points and routing is near the gate, not safely
  above or below it. The runner has no repeat option for routing (`--repeats` only repeats the
  paired turns), so the three routing passes the plan asked for were not completed: only pass 1 ran.
- **The 24 paired latency and token turns were NOT run** (and so no new tool-call failure rate or
  failure reasons for them). The Groq daily quota (200,000 tokens) was used up; the run stopped
  cleanly (exit 4) and the quota resets about 2026-12-16 05:34 UTC. NFR-02 and NFR-03 therefore
  have no new measurement: the figures in the table below are still the 2026-12-03/04 ones, and the
  NFR-02 p95 is still a miss (2 of 8 earlier paired turns failed with `tool_use_failed`, see below).
  The one new fact for NFR-02: routing calls took well under a second each; that is not the
  paired-turn latency.
- Counts for this run: 146 requests (100 routing, 46 retries after rate-limit waits), 0 failed
  calls, 116,149 tokens, 533.8 s of rate-limit waits (excluded from latency).
- **Top routing misses by category.** All 5 misses in this pass were reschedule messages the
  orchestrator answered itself (route `reply`) instead of delegating: r019, r021, r025, r026, r028
  (reschedule: 5 misses of 12; booking, cancellation, FAQ, handoff and reply: 0 misses). The 14 Dec
  runs showed the same pattern: 11 misses each, 7 of 11 in the new-prompt run were reschedule
  messages, and nearly all misses were the model answering directly instead of delegating.
  So "reschedule answered directly" is the dominant miss category; no other category has recurred.
- **Decision.** Still PROVISIONAL, on a stand-in model. NFR-01 is at the gate with no margin, and
  NFR-02 p95 and NFR-03 are not freshly measured. The go/no-go is not final and NFR-04 is not
  settled. #42 stays open until the production model is chosen and run.

**Full measurement on a second stand-in, 2026-12-15 (PROVISIONAL, complete).** The Groq free quota
ran out, so issue #42 was measured in full on the NVIDIA-hosted free endpoint
(`--provider nvidia`, model `minimaxai/minimax-m3.1-flash`, the only MiniMax model that endpoint
lists; no M2.x model was offered, so the newest MiniMax was used). Runs: 3 routing passes on the
100-case set, then the paired phase with `--repeats 3` (24 paired turns, each in both designs),
current orchestrator prompt, the model's default reasoning (nothing hidden or capped), paced under
38 requests a minute. The key is `NVIDIA_API_KEY`, else the file
`~/.config/clinic-spike/nvidia_api_key`; the runner and resume behave as for Groq above, with
no daily budget (HTTP 402, spent credits, stops the run cleanly). Synthetic cases only. This is still a stand-in, not the production model, so
**the go/no-go below stays PROVISIONAL and #42 stays open.**

| Check | Test | Threshold | Measured (PROVISIONAL, NVIDIA MiniMax) | Result |
|---|---|---|---|---|
| Routing accuracy, 3 passes | NFR-01 | >= 95.0% | 99.0%, 99.0%, 99.0% (99 of 100 each) | pass |
| Added latency vs single agent, p50 | NFR-02 | <= 1.5 s | 26.12 s | miss |
| Added latency vs single agent, p95 | NFR-02 | <= 3 s | 64.41 s | miss |
| Tokens per turn vs single agent | NFR-03 | <= 1.8x | 1.23x | pass |

- **Top routing misses by category.** The same single miss in all 3 passes: r054, a `sticky` case
  (booking active with a hold) whose message is an FAQ question, expected route `faq`, routed to
  `booking`. Every other category (booking, reschedule, cancellation, FAQ outside the sticky
  case, handoff, reply) had 0 misses in all 3 passes. This differs from the Groq stand-in, whose
  dominant miss was reschedule answered directly (5 of 12), so the miss pattern is model-specific.
  One repeating miss on a 100-case set is not enough to say the sticky-FAQ rule is wrong.
- **Latency.** The added latency is not a design cost. Each hop of this model takes about 24 s
  (the orchestrator's own calls: p50 23.73 s, p95 53.25 s) because it reasons at its default
  effort, and the multi-agent design makes more calls than the baseline. The measured gap is
  therefore a property of the slow stand-in. It says nothing reliable about the production model,
  and NFR-02 must be judged on that model.
- **Tokens.** 1.23x over 24 pairs, under 1.8x. Routing calls averaged about 1,610 tokens.
- **Tool-call failure rate: 0 of 48 paired turn runs (24 turns x 2 designs), 0 of 300 routing
  calls, and 0 failed requests of 496 in total.** No malformed tool call, no HTTP 400, no timeout.
  There were 6 retries after HTTP 429 in the whole run (1, 3 and 1 in the routing passes, 1 in
  the paired phase), all recovered, with 6 s of back-off recorded separately and excluded from
  latency. This contrasts with Groq `gpt-oss-120b`, which failed scenario 1 with `tool_use_failed`.
  The 0% applies to this model; D55 still makes tool-call reliability a check for the production model.
- **Counts.** Routing passes: 101, 103 and 101 requests, about 160,000 tokens each, 621 to 792 s
  each. Paired phase: 191 requests, 474,721 tokens, 1,697 s, 0 failed turns. No daily limit or
  credit stop was hit.
- **Decision.** Folding FAQ and Cancellation is **PROVISIONAL GO** by the plan 8.8 rule (a missed
  NFR-02 threshold means fold), but the miss is driven by this model's per-call latency, so the
  go is weak and not final. NFR-04 is not settled. Re-run on the production model (see "Production model" at the top of this section).

Where each number comes from:

- **Run 1 (2026-12-03):** the 100 routing calls, and paired turns scenario 2 turns 0 to 2
  (3 completed turns). It also completed scenario 1 turn 0, which the re-run replaced.
- **Re-run (2026-12-04):** scenario 0 turns 0 and 1 and scenario 1 turn 0 (3 completed turns).
  Scenario 1 turn 1 failed and turn 2 did not run.
- The paired figures below are over 8 turns: 6 completed (3 from run 1, 3 from the re-run) and
  2 failed (scenario 1 turns 1 and 2). Run 1 alone (2026-12-03) had 4 completed and 4 failed; the
  re-run (2026-12-04) completed 3 of its 5 turns (scenario 1 turn 1 failed, turn 2 did not run).
- Every figure below is labelled run 1 (2026-12-03), re-run (2026-12-04), or both when it merges
  the two. A figure labelled both says which turns came from which run.

| Check | Test | Threshold | Measured (PROVISIONAL) | Result | From |
|---|---|---|---|---|---|
| Routing accuracy | NFR-01 | >= 95.0% | 95.0% (95 of 100) | pass, with no margin | run 1 (2026-12-03) |
| Added latency vs single agent, p50 | NFR-02 | <= 1.5 s | 0.04 s | pass on 6 of 8 turns; thin | both: 3 turns run 1, 3 turns re-run |
| Added latency vs single agent, p95 | NFR-02 | <= 3 s | unbounded (failed turns) | miss | both: 8 turns, 6 completed as above, 2 failed in the re-run |
| Tokens per turn vs single agent | NFR-03 | <= 1.8x | 0.75x | pass | both: 3 pairs run 1, 3 pairs re-run |

In run 1 (2026-12-03) the p50 was 2.00 s and a miss, resting on 4 completed turns of 8 and the rest failed, so
it was unreliable; it is not a plain miss and was not a measurement of the design. The p50 above
(both runs) now rests on 6 completed turns of 8 and is still a small sample. The p95 (both runs) is a miss because 2
turns failed (both in the re-run), and it will stay a miss until every turn completes.

Fold FAQ and Cancellation into the orchestrator: **PROVISIONAL GO**, but weak: the original go
rested on failed turns, and 2 of 8 turns still fail, so latency is not measured for the whole
set. The p95 miss (NFR-02) means folding under NFR-04, until a run with no failed turns says
otherwise.

How far to trust each number:

- **Routing.** 95 of 100 correct (run 1, 2026-12-03; not repeated in the re-run). All 5 misses are reschedule messages that
  the orchestrator answered itself (route `reply`) instead of delegating: r021, r025, r026, r028
  and r030 (the sticky-routing case "the one on Tuesday", with Reschedule already active).
  Booking, Cancellation, FAQ, handoff and reply routed 100% (18, 12, 16, 14, 28). One more miss
  would have failed the threshold.
- **Latency (both runs).** 6 of 8 paired turns completed (run 1: 4 of 8; re-run: 3 of its 5 turns, replacing run 1's turns for scenarios 0 and 1). The 2 that did not are scenario 1 turn 1, whose
  model call failed, and scenario 1 turn 2, which could not run after it. A failed turn counts as
  an unbounded delay. The orchestrator's own model calls (hop latency) were p50 0.97 s and p95 1.74 s over the
  6 completed turns, both runs (information only). This is weak evidence about the design.
- **Tokens (both runs).** 0.75x over the 6 completed pairs (16,195 against 21,478 tokens; 3 pairs
  from run 1, 3 from the re-run), under 1.8x. Run 1 alone (2026-12-03, 4 completed pairs) gave 1.12x. The baseline carries only the booking skill, so the ratio is
  conservative (see "How the spike measures").

Counts. Both runs together: 151 requests (100 routing, 51 in paired turns), 0 retries, 0
timed-out attempts, 2 failed paired turns (1 failed model call and the turn that could not run after it), 0
failed routing calls, 162,088 tokens, rate-limit waits of 684.9 s (recorded separately and excluded
from latency). Run 1 (2026-12-03): 130 requests, 4 failed, 136,593 tokens, 514.9 s of waits. Re-run
(2026-12-04): 21 requests, 2 failed, 25,495 tokens, 170.0 s of waits. Each day stayed inside the
160,000 daily budget; diagnostic calls are not in these counts. Measured tokens per call, from
`--measure` on 2026-12-02 before either run: 1,064 for a routing call and 1,422 for a paired-turn
call. The two identical small requests in that same `--measure` showed no cached tokens, but
paired-turn calls report `cached_tokens` of 256 to 1,024 (seen in the 2026-12-04 diagnostic, not
in either run's saved results), so Groq does count a repeated prefix; the token counts above are
what was billed against the limits.

Why paired calls failed. The saved results keep only the exception type (`ModelCallFailed`), so a
diagnostic (2026-12-04) replayed scenario 1 turns 0 and 1, one request at a time (about 8,000 tokens). Scenario
1 turn 1 fails with **HTTP 400, error type `invalid_request_error`, code `tool_use_failed`**, in
both designs, after 1 attempt (a 400 is not retried). That is Groq rejecting the model's own
generated tool call, not a dropped connection and not a request our code built wrongly. It
failed in the re-run (2026-12-04) and again in the diagnostic (2026-12-04), so it repeats rather than being a one-off. This is a finding about the stand-in model: `gpt-oss-120b` on Groq produced malformed tool calls in scenario 1 in both designs. It is not a defect in our adapter, and no retry for `tool_use_failed` was added (plan decision D55 makes tool-call reliability a check for the production model). The
connection-retry fix (#94) did not change it, and the re-run's 0 retries mean no connection error
occurred. The earlier diagnostic also saw one `APIConnectionError` (no status) in about 19 calls;
that is what the fix retries. Run 1's scenario 1 turn 1 failure is most likely this same
`tool_use_failed` error, but that is inferred, because its text was not saved. Scenario 0 turn 0
failed in run 1 and completed in the re-run.

Reasoning effort: the requests sent `reasoning_effort: low` and `include_reasoning: false`
(in `extra_body`) with a 1,024-token output cap. The API reports
`completion_tokens_details.reasoning_tokens`: 5 to 55 per call in the 2026-12-04 diagnostic (about 25 on
average) out of 24 to 145 completion tokens, so reasoning is a small part of the 1,064 to 1,422
tokens per call.

Schedule re-estimate (NFR-04): none is made from a provisional result. The fold fallback needs
no backend or UI change (plan 4.6); it removes the FAQ and Cancellation agents and their slices
and puts their flows in the orchestrator.

To make this final, re-run the spike on the production model (D56, NVIDIA-hosted
`minimaxai/minimax-m3.1-flash`, `--provider nvidia` as above) on the endpoint production will use,
once the open D55 item is cleared and any charge is approved, and replace this section with its
output. The spike code still labels every NVIDIA run PROVISIONAL. To measure the paid Anthropic
model instead (by configuration), set `ANTHROPIC_API_KEY` in your own terminal and run:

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

The urgent flow that follows a hit (guidance, priority ticket, hold release with Resume booking,
anonymous counter) is in `assistant/assistant/urgent.py` (issue #48). Out of scope here: the
anonymous cap and the clinician-reviewed set with the 99% recall gate (URG-01).

## Names out of the model, memory and injection (issue #47, plan 8.5 gate 19, 8.7, 12)

- **Redaction** (`assistant/assistant/privacy.py`): every string sent to a model (patient message,
  tool results, specialist output, brief) goes through `Redactor`. Known account and profile names
  become profile labels; phones and emails are removed by shape. Names typed about someone else
  are caught only best-effort.
- **Memory** (`assistant/assistant/memory.py`): one server step writes after a normal turn, from
  patient text only. Four allowed keys, each with a value shape; health details, identifiers and
  numbers are refused. Facts are re-checked on read.
- **Briefs** (`delegation.py`): intents are short snake_case labels and entities are short values;
  free text is replaced or dropped.
- **Injection:** tool results are wrapped as data, and the executor allowlist is unchanged, so
  injected text cannot widen an agent's tools. Tests: `test_privacy.py`, `test_memory.py`,
  `test_injection.py`.

### Measuring it

`python -m assistant.prescreen.report --draft` runs the draft labelled set
(`evals/cases/urgent/draft-set.jsonl`: invented messages, not clinician-reviewed) and prints
stage 1 and stage 2 recall, false positives and per-message latency, marked UNVERIFIED. A set
without reviewer metadata is refused unless `--draft` is given. `--live` also runs the real
classifier (needs `ANTHROPIC_API_KEY`, spends money, never runs in CI). The set format, the
99% gate and the gate report that wraps this are in `docs/launch-gates.md`.

Recorded offline run (stage 1 plus the scripted classifier; 91 messages, one local machine):

| Measure | Result |
|---|---|
| Stage 1 recall on the cases stage 1 should catch | 100% (43/43) |
| Stage 1 false positives on non-urgent messages | 0 of 35 |
| Latency per message, local only | p50 about 1.8 ms, p95 about 4.7 ms |
| Recall with the real classifier; classifier latency | not measured: no Anthropic credentials here |

## Per-agent versions, canary and the prompt-cache layout (issue #55, plan 8.8, 13)

Each agent has a version (prompt plus allowlist) in `assistant/assistant/rollout.py`. A canary
percent is bucketed per session, a rollback or kill switch affects one agent only, and
`assistant/agent_fingerprints.json` records each agent's fingerprint (a hash of its prompt,
allowlist and tool schemas) so CI can tell which agent's evals to run
(`python -m assistant.ci_scope`). The request layout is a stable shared prefix and
sorted tools first, then the agent text, then session context, then today's date, then the clinic
facts block (the branch in effect, every branch with its id, the ids kept from earlier turns, and
the next 14 dates with their weekdays), then the fenced patient message last. A branch named in
chat is in effect until the patient picks another in the Branch box, and the box follows it. Tests: `assistant/tests/test_rollout.py` and `test_ci_scope.py`. Monitoring,
alerts and the outage steps are in `docs/runbook.md`.

## Issue #44: FAQ Agent live

The FAQ Agent is a separate specialist, live behind the orchestrator. The fold of FAQ into the orchestrator is a PROVISIONAL GO from the spike and is not applied here. The 95.0% (95 of 100) routing figure was measured on the stand-in model openai/gpt-oss-120b, not the production model, and stays PROVISIONAL. The orchestrator prompt is unchanged. Also added: a two-clarification handoff limit and internal-id scrubbing in replies.

## Issue #46: Reschedule and Cancellation agents live

The Reschedule and Cancellation Agents are separate specialists, live behind the orchestrator. Folding Cancellation into the orchestrator stays a PROVISIONAL GO from the spike and is not applied here. The routing and fold figures were measured on the stand-in model openai/gpt-oss-120b, not the production model, and stay PROVISIONAL. Staged requests are confirmed only by the Confirm button (`press_confirm_request`), which is in no agent's tool list. The stub backend now enforces the move limit (2), the 2-hour cutoff and a same-service slot check when staging, re-checks started, cutoff and limit at Confirm, releases the old time on a move, and records the reschedule count. A cancellation the patient would rather turn into a move is reported by the Cancellation Agent in `facts`, and the orchestrator then routes to Reschedule (RTE-17).

**Orchestrator prompt changed in #46, routing re-measured.** #46 adds one routing line to `ORCHESTRATOR_PROMPT`: "Move my appointment" is always reschedule, never a cancellation plus a new booking. The earlier 95.0% (95 of 100) figure was for the prompt without it, so it no longer describes this prompt. The routing set was re-run on the stand-in model openai/gpt-oss-120b (Groq free tier, 1 repeat, 2026-12-14), not the production model:

| Orchestrator prompt | Routing accuracy |
|---|---|
| Unchanged prompt from `main`, re-run | 89.0% (89 of 100) |
| With the "Move my appointment" line | 89.0% (89 of 100) |

The unchanged prompt also scored 89%, so the drop from 95% is run-to-run noise on this model and not caused by the new line. Nearly all misses in both runs are the model answering directly instead of delegating (7 of 11 in the new-prompt run were reschedule messages). Routing is still below the 95% NFR-01 threshold on this stand-in model. The fold of Cancellation (and FAQ) into the orchestrator stays PROVISIONAL and is not applied. A run on the production model is still needed before NFR-04 is settled.
