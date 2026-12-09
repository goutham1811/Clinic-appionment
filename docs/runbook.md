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
| `urgent_classifier_outage` | The urgent classifier fails | Messages fall back to keyword screening and emergency guidance still shows. Restore the classifier. See the outage list below. |
| `allowlist_violation` | An agent called a tool outside its allowlist (should be zero) | Treat as a bug or a prompt-injection attempt. Fields: agent, tool, hashed session. Roll the agent back or disable it. |
| `delegation_timeout_spike` | 5 or more model timeouts in an hour | The model provider is slow. Check provider status, then disable the failing specialist if it persists. |
| `handoff_spike` | 20 or more handoffs in an hour | Check `handoffs_by_reason_*`. A spike in one reason points at one agent or one outage. |
| `error_rate_high` | 20% or more of at least 20 assistant turns failed in an hour | Model or Assistant API trouble. See "Assistant API or model down". |

## Cost and latency metrics

From `/admin/monitoring`: `tokens_per_turn`, `turn_model_latency_s`, `hop_latency_s_<agent>` (the
orchestrator hop and each specialist), `cache_hit_rate`, `tool_errors_<tool>_<code>`,
`handoffs_by_reason_<reason>`, `assistant_delegation_timeouts`, and the anonymous urgent count
`assistant_urgent_turns_anonymous`.

## Canary rollout and rollback (per agent)

Each agent has a version made of its prompt and its tool allowlist (`assistant/assistant/rollout.py`).

1. Add the new version and start a canary at a small percent with `Rollout.start_canary(agent, version, percent)`. A session is bucketed by a hash of its session id, so a session sees one version for its whole life.
2. Watch `agent_runs` (filter by `agent` and `agent_version`) and the alerts above for the canary.
3. `promote(agent)` to make it stable, or `rollback(agent)` to drop the canary. After a promotion, `rollback(agent)` restores the previous stable version.
4. Other agents are never touched. The kill switch `disable(agent)` stops one agent without a deploy of the others: the orchestrator tells the patient that flow is temporarily unavailable and offers a handoff or the clinic phone number. `enable(agent)` restores it.

Rollout and kill-switch state is held in memory in the Assistant API process (`app.state.rollout`).
It resets on restart and is not shared between workers. There is no admin control surface yet;
adding one is a follow-up.

CI scope follows the same fingerprints: `python -m assistant.ci_scope --base origin/main` prints
what must run. A changed prompt or allowlist adds that agent's evals plus routing and end-to-end;
every change runs the core set plus all safety, permission and routing cases. After you change a
prompt or an allowlist, regenerate the manifest with `python -m assistant.ci_scope --write`.

## Outages

### One specialist failing

Disable it (`disable(agent)`). The orchestrator offers a handoff or the clinic phone number. The
other agents keep working. Re-enable it once `error_rate_high` and `allowlist_violation` are clear.

### Assistant API or model down

The chat shows the clinic's phone number (`503 assistant_unavailable`, or the same text in the turn
if the model call fails). The urgent pre-screen still runs first, so emergency guidance still
shows. The portals, the backend and the Confirm button for an already staged hold keep working,
because Confirm never goes through the model. Watch `error_rate_high`.

### Redis down

`/health` returns 200 with `status: degraded` and `redis: down`. Task state and caching degrade.
OTP limits, holds and staged actions are unaffected: Postgres is authoritative and Redis is a
disposable cache. Restore Redis and no data needs repair.

### Urgent classifier down

Alert `urgent_classifier_outage`. Messages are screened by keywords only and the emergency card
always shows. Restore the classifier and check `assistant_urgent_turns_anonymous` for the period.
