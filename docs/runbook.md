# Monitoring, alerts, canary and outage runbook (issue #55, plan sections 8.8 and 13)

Everything here is content-free. Alerts, metrics, logs and `agent_runs` carry counts, codes, ids
and timings. They never carry a message, a name, a phone number or a health detail, and an alert
field that is not a number or a short code is refused (`Monitor.alert`). Use synthetic data in any
drill.

## Where to look

- `GET /admin/monitoring` (admin only): counters, tokens per turn, hop latency per agent, cache hit
  rate, tool errors by tool, handoffs by reason, recent alert codes, thresholds, and the stable
  version and kill-switch state of each agent.
- `agent_runs` (Postgres): one row per agent per turn. Hashed session, agent, agent version, tool
  call count, status, latency in ms, tokens in and out, cache read and write tokens.
- Alert log lines: logger `app.alerts`, at ERROR, in the form `ALERT <code> key=value ...`.

## Alerts

Thresholds live in `app/monitoring.py` (`Thresholds`) and use a one-hour window. The same alert is
not repeated for 15 minutes. Starting points, to be tuned with real traffic.

| Code | Fires when | What to do |
| --- | --- | --- |
| `otp_volume_spike` | 100 or more OTP codes sent in an hour | Check for an SMS-pumping pattern. Look at `otp_rate_limited_ip` and `otp_rate_limited_phone`. Lower `otp_per_ip_per_hour` if it is abuse. |
| `otp_ip_cap_hits` | 3 or more per-IP cap refusals in an hour | One address is hammering the endpoint. Block it at the proxy. A shared clinic network may be a false alarm. |
| `otp_phone_cap_hits` | 10 or more per-phone cap refusals in an hour | Someone is targeting a number or a bot retries. Reported apart from IP hits. |
| `staff_lockout` | Any staff, admin or privacy-officer lockout (field `role`) | Confirm the owner of the account. The account unlocks on its own after 15 minutes. |
| `urgent_classifier_outage` | The urgent classifier fails | Messages fall back to keyword screening and emergency guidance still shows. Restore the classifier. Each server process raises its own alert, so one outage gives one alert per process. They share one `outage_id`: group on it. An id starting `local:` came from a process that could not reach Redis. See the outage list below. |
| `allowlist_violation` | An agent called a tool outside its allowlist (should be zero) | Treat as a bug or a prompt-injection attempt. Fields: agent, tool, hashed session. Roll the agent back or disable it. |
| `delegation_timeout_spike` | 5 or more model timeouts in an hour | The model provider is slow. Check provider status, then disable the failing specialist if it persists. |
| `rollout_state_unreadable` | A worker cannot read the shared rollout state | Patients get the unavailable message with the clinic phone and a handoff. Check Postgres and the `agent_rollout` table. Nothing is served from an old copy. |
| `handoff_spike` | 20 or more handoffs in an hour | Check `handoffs_by_reason_*`. A spike in one reason points at one agent or one outage. |
| `error_rate_high` | 20% or more of at least 20 assistant turns failed in an hour | Model or Assistant API trouble. See "Assistant API or model down". |

## Cost and latency metrics

From `/admin/monitoring`: `tokens_per_turn`, `turn_model_latency_s`, `hop_latency_s_<agent>` (the
orchestrator hop and each specialist), `cache_hit_rate`, `tool_errors_<tool>_<code>`,
`handoffs_by_reason_<reason>`, `assistant_delegation_timeouts`, and the anonymous urgent count
`assistant_urgent_turns_anonymous`.

## Canary rollout and rollback (per agent)

Each agent has a version made of its prompt and its tool allowlist (`assistant/assistant/rollout.py`).

Operate it with the agent operator role (`agent_operator`, see `docs/admin-access.md`) through
`/admin/agent-rollout`. No other role can use these routes, and each change is audited.

- `GET /admin/agent-rollout`: each agent's stable version, previous version, canary version and
  percent, and whether it is disabled.
- `POST /admin/agent-rollout/{agent}/canary` with `{"version": "v2", "percent": 10}`: start a
  canary. A session is bucketed by a hash of its session id, so it sees one version for its life.
- `POST .../promote`: make the canary stable. `POST .../rollback`: drop the canary, or after a
  promotion restore the previous stable version.
- `POST .../disable` and `POST .../enable`: the kill switch for one agent. Other agents are never
  touched.

Versions are chosen from the candidates registered in `assistant/assistant/rollout.py`
(`CANDIDATES`). A new version is added there in a reviewed change, never typed in by an operator.
An unknown version, a percent outside 0 to 100, promoting with no canary, or rolling back with
nothing to roll back is refused (`422` or `409`).

1. Add the candidate version in code and deploy it. Start a canary at a small percent.
2. Watch `agent_runs` (filter by `agent` and `agent_version`) and the alerts above for the canary.
3. Promote it, or roll it back.
4. In an incident, disable the agent. The patient is told that flow is unavailable and is offered
   the clinic phone number and a handoff. The urgent pre-screen runs before the orchestrator and
   keeps working with every agent disabled.

State lives in Postgres (table `agent_rollout`), so it survives restarts and is shared by every
worker. Each worker re-reads it at most every `ROLLOUT_REFRESH_SECONDS` (default 5), so a disable
or rollback is in force on every worker within that many seconds. If the state cannot be read, a
worker does not guess and does not serve from an old copy: the patient gets the "unavailable, call
the clinic" message with the clinic phone and a handoff offer, and the `rollout_state_unreadable`
alert fires. Each change is audited (`rollout.<action>`: who, agent, versions before and after) and
counted (`rollout_<action>`). If the audit or metrics write fails the failure is logged by
exception type only and the change still stands.

CI scope follows the same fingerprints: `python -m assistant.ci_scope --base origin/main` prints
what must run. A changed prompt, allowlist or tool schema adds that agent's evals plus routing and
end-to-end; every change runs the core set plus all safety, permission and routing cases. After you
change a prompt, an allowlist or a tool schema, regenerate the manifest with
`python -m assistant.ci_scope --write`.

## Outages

### One specialist failing

Disable it (`disable(agent)`). The orchestrator offers a handoff or the clinic phone number. The
other agents keep working. Re-enable it once `error_rate_high` and `allowlist_violation` are clear.

### Assistant API or model down

The chat shows the clinic's phone number (`503 assistant_unavailable`, or the same text in the turn
if the model call fails). The urgent pre-screen still runs first, so emergency guidance still
shows. The staff and admin screens, the backend and the Confirm button for an already staged hold keep working,
because Confirm never goes through the model. Watch `error_rate_high`.

### Redis down

`/health` returns 200 with `status: degraded` and `redis: down`. Task state and caching degrade.
OTP limits, holds and staged actions are unaffected: Postgres is authoritative and Redis is a
disposable cache. Restore Redis and no data needs repair.

### Urgent classifier down

Alert `urgent_classifier_outage`. Messages are screened by keywords only and the emergency card
always shows. Restore the classifier and check `assistant_urgent_turns_anonymous` for the period.

One alert per server process is expected for a single outage. Every alert carries an `outage_id`
(the outage's start time in milliseconds, set by the first process to fail and held in Redis).
Alerts with the same `outage_id` belong to one outage. An id starting `local:` came from a process
that could not reach Redis; treat it as that process's own outage.

## Changing a retention period

- An admin changes a retention period (`keep_days` of a data class) on the admin's Retention screen (under Privacy Management), which uses `GET /admin/retention` and `PUT /admin/retention/{data_class}`. See [admin-config.md](admin-config.md#retention-periods) for the limits and refusals.
- The route audits the change as `admin.retention.update` with who, when, the data class and the old and new value. Record the approver in the change ticket: the audit entry does not hold it.
- The owner approves each change, and every value must match what the legal advisor has signed off under #23.
- The legal advisor's final retention values (#23) must be set in the table before launch. Until then the 30-day waitlist period (D58) and the other defaults in plan section 12 are provisional.
- The next retention run follows the new value (PRV-04). Shortening a period removes older data at that run, so check the value twice. The page asks first when a period gets shorter, and says so again once it is saved.
- The deletion page tells patients that appointment records are kept until their retention period ends (`frontend/src/legal-text.json`). It states no number, so it need not change when `appointment_record` does.
