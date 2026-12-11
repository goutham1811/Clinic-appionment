"""Shared storage for the urgent pre-screen's runtime state (issue #118, plan 8.2, D42, D50).

The assistant package holds only the ``PrescreenStorage`` interface. This module supplies the
implementations it is given:

- Redis holds the live state: the circuit breaker, the capped and expiring list of sessions that
  already saw the full emergency card, and the "outage is open" gate. Redis is a disposable cache,
  so losing it only means the full card shows again.
- PostgreSQL holds the outage record (``outage_records``): kind, start, end and a count of
  unscreened messages. No session id, message text, name or phone ever goes in it.

Rules kept here:

- Every Redis call has a short fixed timeout and no retries, so a down or hung Redis costs the
  patient at most that timeout. ``FallbackStorage`` (in the assistant package) then uses
  in-process memory and skips Redis for a while.
- PostgreSQL writes run on one background thread behind a bounded queue. The patient's message
  never waits on the database, and a full queue drops the write rather than the message.
- Only hashed session ids and counts are stored, and errors are logged by class name only.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime

from assistant.prescreen.storage import DEFAULT_SESSION_CAP, BreakerState
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from sqlalchemy import Connection, Engine, text

from app.config import Settings

log = logging.getLogger("app.prescreen_storage")

REDIS_TIMEOUT_S = 0.1  # fixed, for connect and for every command
SEEN_TTL_S = 24 * 3600  # a session sees the full card again after a day
OUTAGE_KIND = "urgent_classifier_outage"
_WRITE_QUEUE_SIZE = 1000

P = "prescreen:"
BREAKER_KEY, PROBE_KEY = P + "breaker", P + "probe"
SEEN_KEY = P + "seen"
OUTAGE_SESSIONS_KEY = P + "outage:sessions"
OUTAGE_ID_KEY = P + "outage:id"
OUTAGE_ID_TTL_S = 300  # a label for alerts only; it gates nothing


def make_prescreen_redis(settings: Settings) -> Redis:
    """A Redis client of its own: short fixed timeouts and no retries (rule 10)."""
    return Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_timeout=REDIS_TIMEOUT_S,
        socket_connect_timeout=REDIS_TIMEOUT_S,
        retry=Retry(NoBackoff(), 0),
        retry_on_timeout=False,
    )


def _epoch(value: datetime) -> float:
    return value.timestamp()


class RedisPrescreenState:
    """The live state in Redis. Every method may raise; the caller falls back to memory."""

    def __init__(
        self,
        redis: Redis,
        *,
        session_cap: int = DEFAULT_SESSION_CAP,
        ttl_s: int = SEEN_TTL_S,
    ) -> None:
        self._r = redis
        self._cap = session_cap
        self._ttl_s = ttl_s

    # --- circuit breaker
    def breaker_state(self) -> BreakerState:
        pipe = self._r.pipeline(transaction=False)
        pipe.hgetall(BREAKER_KEY)
        pipe.exists(PROBE_KEY)
        fields, probe_alive = pipe.execute()
        if not fields:
            return BreakerState()
        opened = fields.get("opened_at")
        return BreakerState(
            failures=int(fields.get("failures", 0)),
            opened_at=datetime.fromtimestamp(float(opened), UTC) if opened else None,
            # the probe claim expires, so a prober that died does not keep the breaker shut
            probing=fields.get("probing") == "1" and bool(probe_alive),
        )

    def save_breaker_state(self, state: BreakerState) -> None:
        if state == BreakerState():
            self._r.delete(BREAKER_KEY, PROBE_KEY)
            return
        fields = {"failures": state.failures, "probing": "1" if state.probing else "0"}
        pipe = self._r.pipeline(transaction=True)
        pipe.delete(BREAKER_KEY)
        pipe.hset(BREAKER_KEY, mapping=fields)
        if state.opened_at is not None:
            pipe.hset(BREAKER_KEY, "opened_at", _epoch(state.opened_at))
        if not state.probing:
            pipe.delete(PROBE_KEY)
        pipe.execute()

    def claim_probe(self, open_seconds: float) -> bool:
        won = self._r.set(PROBE_KEY, "1", nx=True, px=max(1, int(open_seconds * 1000)))
        if not won:
            return False
        self._r.hset(BREAKER_KEY, "probing", "1")
        return True

    # --- sessions that already saw the full card (hashed ids, capped, expiring)
    def _add_capped(self, key: str, member: str, *, only_new: bool) -> bool:
        now = time.time()
        pipe = self._r.pipeline(transaction=False)
        pipe.zremrangebyscore(key, "-inf", now - self._ttl_s)
        pipe.zadd(key, {member: now}, nx=only_new)
        pipe.zremrangebyrank(key, 0, -self._cap - 1)
        pipe.expire(key, self._ttl_s)
        added = pipe.execute()[1]
        return bool(added)

    def first_unscreened(self, session_hash: str) -> bool:
        return self._add_capped(SEEN_KEY, session_hash, only_new=True)

    # --- classifier outage: the affected sessions only; whether an outage is open lives in
    # PostgreSQL
    def clear_outage_sessions(self) -> None:
        self._r.delete(OUTAGE_SESSIONS_KEY)

    def outage_id(self, now: datetime) -> str:
        """The label the first process to ask set; every other process reads the same one."""
        pipe = self._r.pipeline(transaction=False)
        pipe.set(OUTAGE_ID_KEY, str(int(now.timestamp() * 1000)), nx=True, ex=OUTAGE_ID_TTL_S)
        pipe.get(OUTAGE_ID_KEY)
        return pipe.execute()[1]

    def clear_outage_id(self) -> None:
        self._r.delete(OUTAGE_ID_KEY)

    def add_unscreened(self, session_hash: str, now: datetime, card: str) -> None:
        self._add_capped(OUTAGE_SESSIONS_KEY, session_hash, only_new=False)

    def affected_sessions(self) -> list[str]:
        return list(self._r.zrange(OUTAGE_SESSIONS_KEY, 0, -1))


class PgOutageWriter:
    """Writes the content-free outage row on one background thread (rule 3).

    The queue is bounded: when it is full the write is dropped and the message goes on.
    ``flush`` waits for the queue to drain; tests use it, requests never do.
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._queue: queue.Queue[tuple[bool, Callable[..., object]]] = queue.Queue(
            _WRITE_QUEUE_SIZE
        )
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def _submit(self, work: Callable[[Connection], object], *, database: bool = True) -> None:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, daemon=True, name="prescreen-pg")
                self._thread.start()
        try:
            self._queue.put_nowait((database, work))
        except queue.Full:
            log.warning("outage write dropped: queue full")

    def _run(self) -> None:
        while True:
            database, work = self._queue.get()
            try:
                if database:
                    with self._engine.begin() as conn:
                        work(conn)
                else:
                    work()
            except Exception as exc:  # noqa: BLE001  (a failed outage write must not matter)
                log.warning("outage write failed: %s", type(exc).__name__)
            finally:
                self._queue.task_done()

    def flush(self) -> None:
        self._queue.join()

    def then(self, work: Callable[[], object]) -> None:
        """Run non-database work in queue order, after the writes queued before it."""
        self._submit(work, database=False)

    @staticmethod
    def _lock_marker(conn: Connection):
        """Lock this kind's marker row (creating it) so opens and closes apply one at a time."""
        conn.execute(
            text("INSERT INTO outage_markers (kind) VALUES (:kind) ON CONFLICT DO NOTHING"),
            {"kind": OUTAGE_KIND},
        )
        return conn.execute(
            text(
                "SELECT last_closed_at, pending_open_at FROM outage_markers "
                "WHERE kind = :kind FOR UPDATE"
            ),
            {"kind": OUTAGE_KIND},
        ).one()

    def open(self, now: datetime, on_new: Callable[[], object] | None = None) -> None:
        def work(conn: Connection) -> None:
            last_closed, pending = self._lock_marker(conn)
            params = {"kind": OUTAGE_KIND, "now": now}
            is_open = conn.execute(
                text("SELECT 1 FROM outage_records WHERE kind = :kind AND ended_at IS NULL"),
                params,
            ).first()
            if is_open:
                # Same outage, or a new one whose earlier close has not landed yet: remember it.
                if pending is None or now > pending:
                    conn.execute(
                        text("UPDATE outage_markers SET pending_open_at = :now WHERE kind = :kind"),
                        params,
                    )
                return
            if last_closed is not None and last_closed > now:
                # A late open: a close after it landed first. Record it already closed, unless
                # a row already covers it.
                conn.execute(
                    text(
                        "INSERT INTO outage_records (kind, started_at, ended_at) "
                        "SELECT :kind, :now, :closed WHERE NOT EXISTS "
                        "(SELECT 1 FROM outage_records WHERE kind = :kind AND ended_at >= :now)"
                    ),
                    {**params, "closed": last_closed},
                )
                return
            conn.execute(
                text("INSERT INTO outage_records (kind, started_at) VALUES (:kind, :now)"),
                params,
            )
            if on_new is not None:
                on_new()

        self._submit(work)

    def add_unscreened(self, now: datetime) -> None:
        def work(conn: Connection) -> None:
            conn.execute(
                text(
                    "UPDATE outage_records SET unscreened_messages = unscreened_messages + 1 "
                    "WHERE id = (SELECT max(id) FROM outage_records "
                    "WHERE kind = :kind AND ended_at IS NULL)"
                ),
                {"kind": OUTAGE_KIND},
            )

        self._submit(work)

    def close(self, now: datetime) -> None:
        def work(conn: Connection) -> None:
            _, pending = self._lock_marker(conn)
            params = {"kind": OUTAGE_KIND, "now": now}
            conn.execute(
                text(
                    "UPDATE outage_markers SET last_closed_at = "
                    "GREATEST(COALESCE(last_closed_at, :now), :now) WHERE kind = :kind"
                ),
                params,
            )
            # Only an outage that started at or before this close ends with it.
            conn.execute(
                text(
                    "UPDATE outage_records SET ended_at = :now "
                    "WHERE kind = :kind AND ended_at IS NULL AND started_at <= :now"
                ),
                params,
            )
            if pending is not None:
                conn.execute(
                    text("UPDATE outage_markers SET pending_open_at = NULL WHERE kind = :kind"),
                    params,
                )
                if pending <= now:
                    # An open skipped behind a later outage's row: record it up to this close
                    # unless a row already covers it.
                    conn.execute(
                        text(
                            "INSERT INTO outage_records (kind, started_at, ended_at) "
                            "SELECT :kind, :pending, :now WHERE NOT EXISTS "
                            "(SELECT 1 FROM outage_records WHERE kind = :kind "
                            "AND started_at <= :now AND ended_at >= :pending)"
                        ),
                        {**params, "pending": pending},
                    )
                else:
                    # An open skipped while the earlier outage looked open began after this close.
                    conn.execute(
                        text(
                            "INSERT INTO outage_records (kind, started_at) SELECT :kind, :pending "
                            "WHERE NOT EXISTS (SELECT 1 FROM outage_records "
                            "WHERE kind = :kind AND ended_at IS NULL)"
                        ),
                        {**params, "pending": pending},
                    )

        self._submit(work)


class SharedPrescreenStorage:
    """``PrescreenStorage`` for the backend: Redis for live state, PostgreSQL for the outage row.

    PostgreSQL owns the outage row and Redis never decides whether an outage is open. Any process
    closes whatever row is open on a success, so another worker or a restart cannot leave one
    open. Healthy traffic queues that close at most once per retry period. The affected-session list
    stays readable after recovery and is cleared when the next outage opens.
    ``app.state.prescreen_storage`` wraps this in one
    long-lived ``FallbackStorage``.
    """

    def __init__(
        self,
        redis_state: RedisPrescreenState,
        outages: PgOutageWriter,
        *,
        retry_after_s: float = 5.0,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._redis = redis_state
        self._outages = outages
        self._dirty = False
        self._next_close_at = 0.0
        self._retry_after_s = retry_after_s
        self._monotonic = monotonic
        self._redis_skip_until = 0.0

    def _redis_outage(self, call: Callable[[], object]) -> object | None:
        """An outage-side Redis call: None when Redis is skipped or fails.

        The PG row never waits.
        """
        if self._monotonic() < self._redis_skip_until:
            return None
        try:
            return call()
        except Exception as exc:  # noqa: BLE001
            self._redis_skip_until = self._monotonic() + self._retry_after_s
            log.warning("outage state in redis unavailable: %s", type(exc).__name__)
            return None

    def _clear_sessions(self) -> None:
        self._redis_outage(self._redis.clear_outage_sessions)

    @classmethod
    def create(cls, settings: Settings, engine: Engine, **redis_options) -> SharedPrescreenStorage:
        state = RedisPrescreenState(make_prescreen_redis(settings), **redis_options)
        return cls(state, PgOutageWriter(engine))

    def flush(self) -> None:
        self._outages.flush()

    def breaker_state(self) -> BreakerState:
        return self._redis.breaker_state()

    def save_breaker_state(self, state: BreakerState) -> None:
        self._redis.save_breaker_state(state)

    def claim_probe(self, open_seconds: float) -> bool:
        return self._redis.claim_probe(open_seconds)

    def first_unscreened(self, session_hash: str) -> bool:
        return self._redis.first_unscreened(session_hash)

    def open_outage(self, now: datetime) -> bool | None:
        self._dirty = True
        self._outages.open(now, self._clear_sessions)
        return None  # the alert gate is this process's own; the row is PostgreSQL's

    def close_outage(self, now: datetime) -> None:
        """Queue the idempotent close. Healthy traffic queues it at most once per retry period."""
        if not self._dirty and self._monotonic() < self._next_close_at:
            return
        self._dirty = False
        self._next_close_at = self._monotonic() + self._retry_after_s
        self._outages.close(now)  # PostgreSQL closes whatever row is open, whoever opened it
        self._outages.then(lambda: self._redis_outage(self._redis.clear_outage_id))

    def outage_id(self, now: datetime) -> str:
        label = self._redis.outage_id(now)
        return label if label is not None else str(int(now.timestamp() * 1000))

    def add_unscreened(self, session_hash: str, now: datetime, card: str) -> None:
        self._outages.add_unscreened(now)
        self._outages.then(
            lambda: self._redis_outage(lambda: self._redis.add_unscreened(session_hash, now, card))
        )

    def affected_sessions(self) -> list[str]:
        return self._redis.affected_sessions()
