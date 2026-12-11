"""Alerts, per-agent run records and cost and latency metrics (plan sections 8.8 and 13).

Content-free by construction. An alert is a code plus numbers and short identifiers, and
``Monitor.alert`` refuses any field that could carry free text. ``agent_runs`` rows hold a hashed
session id, the agent and its version, and counts and timings only. Thresholds are starting
points, set in one place.
"""

import logging
import re
from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from app.metrics import Metrics

log = logging.getLogger("app.alerts")

SAFE_FIELD = re.compile(r"^[a-z0-9_.:-]{1,40}$")
MAX_ALERTS_KEPT = 100

# Alert codes (docs/runbook.md lists what to do for each).
OTP_VOLUME_SPIKE = "otp_volume_spike"
OTP_IP_CAP_HITS = "otp_ip_cap_hits"
OTP_PHONE_CAP_HITS = "otp_phone_cap_hits"
STAFF_LOCKOUT = "staff_lockout"
CLASSIFIER_OUTAGE = "urgent_classifier_outage"
ALLOWLIST_VIOLATION = "allowlist_violation"
DELEGATION_TIMEOUT_SPIKE = "delegation_timeout_spike"
HANDOFF_SPIKE = "handoff_spike"
ERROR_RATE_HIGH = "error_rate_high"
ROLLOUT_STATE_UNREADABLE = "rollout_state_unreadable"
ALERT_CODES = frozenset(
    {
        OTP_VOLUME_SPIKE,
        OTP_IP_CAP_HITS,
        OTP_PHONE_CAP_HITS,
        STAFF_LOCKOUT,
        CLASSIFIER_OUTAGE,
        ALLOWLIST_VIOLATION,
        DELEGATION_TIMEOUT_SPIKE,
        HANDOFF_SPIKE,
        ERROR_RATE_HIGH,
        ROLLOUT_STATE_UNREADABLE,
    }
)


@dataclass(frozen=True)
class Thresholds:
    window_s: int = 3600
    otp_requests: int = 100  # OTP codes sent in the window
    ip_cap_hits: int = 3  # per-IP cap refusals in the window
    phone_cap_hits: int = 10  # per-phone cap refusals in the window
    delegation_timeouts: int = 5
    handoffs: int = 20
    error_rate: float = 0.2  # share of assistant turns that failed
    min_turns: int = 20  # no rate alert below this many turns
    cooldown_s: int = 900  # the same alert is not repeated inside this time


class Monitor:
    def __init__(self, engine: Engine, metrics: Metrics, now, thresholds: Thresholds | None = None):
        self._engine = engine
        self.metrics = metrics
        self._now = now
        self.thresholds = thresholds or Thresholds()
        self._last: dict[str, datetime] = {}
        self.recent: deque[dict[str, Any]] = deque(maxlen=MAX_ALERTS_KEPT)
        metrics.subscribe(self._on_metric)

    # ------------------------------------------------------------------ alerts

    def alert(self, code: str, **fields: Any) -> bool:
        """Raise an alert unless the same one fired inside the cooldown. Returns True if raised."""
        if code not in ALERT_CODES:
            raise ValueError(f"unknown alert code {code!r}")
        for key, value in fields.items():
            ok = isinstance(value, bool | int | float) or (
                isinstance(value, str) and SAFE_FIELD.fullmatch(value) is not None
            )
            if not ok:
                raise ValueError(f"alert field {key!r} must be a number or a short code")
        # The cooldown is per code and per named subject (role, agent); counts change every time.
        key = code + "".join(
            f"|{k}={v}"
            for k, v in sorted(fields.items())
            if isinstance(v, str) and k != "outage_id"
        )
        now = self._now()
        last = self._last.get(key)
        if last is not None and (now - last).total_seconds() < self.thresholds.cooldown_s:
            return False
        self._last[key] = now
        self.recent.append({"code": code, "at": now.isoformat(), **fields})
        self.metrics.inc(f"alerts_{code}")
        log.error("ALERT %s %s", code, " ".join(f"{k}={v}" for k, v in sorted(fields.items())))
        return True

    def raise_alert(self, name: str, outage_id: str | None = None) -> None:
        """The pre-screen's alert sink (``prescreen.outage.Alerts``)."""
        self.alert(name, **({} if outage_id is None else {"outage_id": outage_id}))

    def _on_metric(self, name: str) -> None:
        t, m = self.thresholds, self.metrics
        if name == "otp_requests":
            count = m.count_since(name, t.window_s)
            if count >= t.otp_requests:
                self.alert(OTP_VOLUME_SPIKE, count=count, window_s=t.window_s)
        elif name == "otp_rate_limited_ip":
            count = m.count_since(name, t.window_s)
            if count >= t.ip_cap_hits:
                self.alert(OTP_IP_CAP_HITS, count=count, window_s=t.window_s)
        elif name == "otp_rate_limited_phone":
            count = m.count_since(name, t.window_s)
            if count >= t.phone_cap_hits:
                self.alert(OTP_PHONE_CAP_HITS, count=count, window_s=t.window_s)
        elif name.startswith("staff_lockouts_"):
            role = name.removeprefix("staff_lockouts_")
            if SAFE_FIELD.fullmatch(role):
                self.alert(STAFF_LOCKOUT, role=role)
        elif name == "assistant_delegation_timeouts":
            count = m.count_since(name, t.window_s)
            if count >= t.delegation_timeouts:
                self.alert(DELEGATION_TIMEOUT_SPIKE, count=count, window_s=t.window_s)
        elif name == "assistant_handoffs":
            count = m.count_since(name, t.window_s)
            if count >= t.handoffs:
                self.alert(HANDOFF_SPIKE, count=count, window_s=t.window_s)
        elif name in ("assistant_turns", "assistant_turn_failures"):
            turns = m.count_since("assistant_turns", t.window_s)
            failed = m.count_since("assistant_turn_failures", t.window_s)
            if turns >= t.min_turns and failed / turns >= t.error_rate:
                self.alert(ERROR_RATE_HIGH, turns=turns, failed=failed, window_s=t.window_s)

    # ------------------------------------------------------------------ per-turn records

    def record_turn(self, **kwargs: Any) -> None:
        """Never lets a monitoring failure fail the patient's turn; logs the exception type only."""
        try:
            self._record_turn(**kwargs)
        except Exception as exc:
            log.error("record_turn_failed error=%s", type(exc).__name__)

    def _record_turn(
        self,
        *,
        session_hash: str,
        result: Any | None,
        status: str,
        urgent: bool,
        authenticated: bool,
    ) -> None:
        """One ``agent_runs`` row per agent that ran, plus counters. Counts and timings only."""
        m = self.metrics
        m.inc("assistant_turns")
        if status != "ok":
            m.inc("assistant_turn_failures")
        if urgent:
            m.inc("assistant_urgent_turns")
            if not authenticated:
                m.inc("assistant_urgent_turns_anonymous")
        if result is None:
            return
        for rejection in result.rejections:
            if rejection.reason == "not_allowed":
                self.alert(
                    ALLOWLIST_VIOLATION,
                    agent=rejection.agent,
                    tool=_code(rejection.tool),
                    session=rejection.session_hash,
                )
        for _agent, tool, code in result.tool_errors:
            m.inc(f"tool_errors_{_code(tool)}_{_code(code)}")
        if result.timeouts:
            m.inc("assistant_delegation_timeouts", result.timeouts)
        if result.handoff:
            m.inc("assistant_handoffs")
            reason = _code(str(result.handoff.get("reason_code", "unknown")))
            m.inc(f"handoffs_by_reason_{reason}")
        m.observe("tokens_per_turn", result.total_tokens)
        m.observe("turn_model_latency_s", result.model_latency_s)
        read = sum(c.usage.cache_read_input_tokens for c in result.calls)
        written = sum(c.usage.cache_creation_input_tokens for c in result.calls)
        fresh = sum(c.usage.input_tokens for c in result.calls)
        if read + written + fresh:
            m.observe("cache_hit_rate", read / (read + written + fresh))
        rows = []
        for role in dict.fromkeys(c.role for c in result.calls):
            mine = [c for c in result.calls if c.role == role]
            m.observe(f"hop_latency_s_{_code(role)}", sum(c.latency_s for c in mine))
            rows.append(
                {
                    "h": session_hash,
                    "a": role,
                    "v": result.versions.get(role, ""),
                    "t": result.tool_calls.get(role, 0),
                    "s": status,
                    "l": round(sum(c.latency_s for c in mine) * 1000),
                    "i": sum(c.usage.input_tokens for c in mine),
                    "o": sum(c.usage.output_tokens for c in mine),
                    "r": sum(c.usage.cache_read_input_tokens for c in mine),
                    "w": sum(c.usage.cache_creation_input_tokens for c in mine),
                }
            )
        if rows:
            with self._engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO agent_runs (session_hash, agent, agent_version, "
                        "tool_call_count, status, latency_ms, tokens_in, tokens_out, "
                        "cache_read_tokens, cache_write_tokens) "
                        "VALUES (:h, :a, :v, :t, :s, :l, :i, :o, :r, :w)"
                    ),
                    rows,
                )

    def snapshot(self) -> dict[str, Any]:
        data = self.metrics.snapshot()
        data["recent_alerts"] = list(self.recent)
        data["thresholds"] = {k: v for k, v in vars(self.thresholds).items()}
        return data

    def with_thresholds(self, **changes: Any) -> None:
        self.thresholds = replace(self.thresholds, **changes)


def _code(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]", "_", value.lower())[:40]
    return cleaned or "unknown"
