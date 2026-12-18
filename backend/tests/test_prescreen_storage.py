"""The pre-screen's shared state in real Redis and PostgreSQL (issue #118).

Covers rules 2, 3, 4, 5, 8, 9 and 10 of the issue: Redis down or slow falls back to memory and
the full emergency card; Redis holds the capped, expiring lists; outage rows are content-free;
two processes agree through Redis.
"""

import json
import socket
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from assistant.clock import FakeClock
from assistant.prescreen import (
    BranchContact,
    PreScreen,
    PrescreenConfig,
    RecordingAlerts,
    ScriptedClassifier,
)
from assistant.prescreen.storage import BreakerState
from sqlalchemy import text

from app.prescreen_storage import (
    REDIS_TIMEOUT_S,
    PgOutageWriter,
    RedisPrescreenState,
    SharedPrescreenStorage,
    make_prescreen_redis,
)

BACKEND_DIR = Path(__file__).resolve().parent.parent  # the worker imports ``tests.*``
NOW = datetime(2026, 3, 2, 3, 30, tzinfo=UTC)
BRANCHES = [BranchContact("branch-1", "Test Branch", "000")]
NOT_BOOKING = "What are your timings on Sunday"
FAIL = ConnectionError("down")


def shared(settings, engine, **kwargs) -> SharedPrescreenStorage:
    return SharedPrescreenStorage.create(settings, engine, **kwargs)


def screen_on(storage, script, alerts=None, clock=None):
    classifier = ScriptedClassifier(script)
    screen = PreScreen(
        classifier,
        clock or FakeClock(NOW),
        BRANCHES,
        config=PrescreenConfig(classifier_timeout_s=0.5),
        alerts=alerts,
        storage=storage,
        hash_session=lambda s: f"h:{s}",
    )
    return screen, classifier


def rows(engine):
    with engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT kind, started_at, ended_at, unscreened_messages FROM outage_records "
                "ORDER BY id"
            )
        ).all()


# ---------------------------------------------------------------- the Redis implementation


def test_redis_breaker_state_round_trips_and_resets(settings, redis_client):
    state = RedisPrescreenState(make_prescreen_redis(settings))
    assert state.breaker_state() == BreakerState()
    state.save_breaker_state(BreakerState(3, NOW, False))
    assert state.breaker_state() == BreakerState(3, NOW, False)
    state.save_breaker_state(BreakerState())
    assert state.breaker_state() == BreakerState()
    assert redis_client.keys("prescreen:breaker*") == []


def test_redis_claim_probe_has_one_winner_and_a_dead_prober_is_replaced(settings, redis_client):
    state = RedisPrescreenState(make_prescreen_redis(settings))
    state.save_breaker_state(BreakerState(3, NOW, False))
    assert state.claim_probe(60.0) is True
    assert state.claim_probe(60.0) is False
    assert state.breaker_state().probing is True
    redis_client.delete("prescreen:probe")  # the prober died: its claim expired
    assert state.breaker_state().probing is False
    assert state.claim_probe(60.0) is True


def test_redis_first_unscreened_then_not_and_the_list_is_capped_and_expires(settings, redis_client):
    state = RedisPrescreenState(make_prescreen_redis(settings), session_cap=3, ttl_s=3600)
    assert state.first_unscreened("a") is True
    assert state.first_unscreened("a") is False
    for name in ("b", "c", "d"):
        state.first_unscreened(name)
    assert redis_client.zcard("prescreen:seen") == 3  # capped
    assert state.first_unscreened("a") is True  # the oldest was evicted: full card again
    assert 0 < redis_client.ttl("prescreen:seen") <= 3600
    assert redis_client.zrange("prescreen:seen", 0, -1) == ["c", "d", "a"]


def test_redis_entries_older_than_the_ttl_are_dropped(settings, redis_client):
    state = RedisPrescreenState(make_prescreen_redis(settings), ttl_s=100)
    redis_client.zadd("prescreen:seen", {"old": time.time() - 500})
    assert state.first_unscreened("old") is True  # it had aged out


def test_redis_holds_only_the_affected_sessions_and_clears_them_on_demand(settings, redis_client):
    state = RedisPrescreenState(make_prescreen_redis(settings))
    state.add_unscreened("h1", NOW, "full")
    state.add_unscreened("h2", NOW, "reminder")
    assert sorted(state.affected_sessions()) == ["h1", "h2"]
    state.clear_outage_sessions()
    assert state.affected_sessions() == []


# ----------------------------------------------------- rule 5: outage rows hold counts only


def test_pg_outage_row_has_times_and_a_count_and_nothing_else(settings, db, redis_client):
    storage = shared(settings, db)
    storage.open_outage(NOW)
    storage.open_outage(NOW)  # a second worker saw it too: still one row
    storage.add_unscreened("h1", NOW, "full")
    storage.add_unscreened("h2", NOW, "full")
    storage.add_unscreened("h2", NOW, "reminder")
    storage.flush()
    [row] = rows(db)
    assert row == ("urgent_classifier_outage", NOW, None, 3)
    storage.close_outage(NOW + timedelta(seconds=90))
    storage.flush()
    assert rows(db) == [("urgent_classifier_outage", NOW, NOW + timedelta(seconds=90), 3)]
    with db.connect() as conn:  # the table has no column that could hold an id or text
        columns = conn.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'outage_records'"
            )
        ).scalars()
        assert set(columns) == {"id", "kind", "started_at", "ended_at", "unscreened_messages"}


def test_a_full_outage_through_prescreen_leaves_one_content_free_row_and_one_alert(
    settings, db, redis_client
):
    alerts = RecordingAlerts()
    storage = shared(settings, db)
    screen, _ = screen_on(storage, [FAIL, FAIL, FAIL, FAIL], alerts)
    for _ in range(4):
        screen.screen("zzqx-sentinel " + NOT_BOOKING, session_id="raw-session-9")
    storage.flush()
    assert alerts.names == ["urgent_classifier_outage"]
    [(kind, started, ended, count)] = rows(db)
    assert (kind, ended, count) == ("urgent_classifier_outage", None, 4)
    blob = repr(redis_client.keys("*")) + repr(
        [
            redis_client.zrange(k, 0, -1)
            for k in redis_client.keys("prescreen:*")
            if redis_client.type(k) == "zset"
        ]
    )
    assert "zzqx" not in blob and "h:raw-session-9" in blob
    assert blob.replace("h:raw-session-9", "").count("raw-session-9") == 0  # only the hash


def test_pg_writes_never_block_the_caller(settings, db, redis_client):
    release = threading.Event()
    writer = PgOutageWriter(db)
    writer._submit(lambda conn: release.wait(5))  # the database is busy
    started = time.perf_counter()
    for _ in range(50):
        writer.add_unscreened(NOW)
    assert time.perf_counter() - started < 0.5
    release.set()
    writer.flush()


# --- rules 2, 3, 8, 10: Redis down or slow, the patient still gets a card


def closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def blackhole():
    """A server that accepts connections and never answers, like a hung Redis."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(16)
    held = []
    stop = threading.Event()

    def accept():
        server.settimeout(0.1)
        while not stop.is_set():
            try:
                held.append(server.accept()[0])
            except OSError:
                continue

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    yield server.getsockname()[1]
    stop.set()
    thread.join()
    for conn in held:
        conn.close()
    server.close()


def storage_at(settings, db, port):
    return shared(settings.model_copy(update={"redis_url": f"redis://127.0.0.1:{port}/0"}), db)


def test_urg_21_redis_down_the_message_is_screened_and_the_full_card_shows_every_time(
    settings, db, redis_client
):
    alerts = RecordingAlerts()
    storage = storage_at(settings, db, closed_port())
    screen, classifier = screen_on(storage, [FAIL] * 5, alerts)
    results = [screen.screen(NOT_BOOKING, session_id="s1") for _ in range(5)]
    assert [r.card for r in results] == ["full"] * 5  # never the reminder
    assert all(r.unscreened and r.notice for r in results)
    assert alerts.names == ["urgent_classifier_outage"]
    assert len(classifier.texts) == 3  # the in-process breaker still opens
    urgent = screen_on(storage, [True])[0].screen(NOT_BOOKING, session_id="s2")
    assert urgent.urgent is True  # screening itself is untouched
    assert screen_on(storage, [])[0].screen("I have chest pain", session_id="s3").stage == "keyword"
    storage.flush()  # no background write may still run when the database is reset


@pytest.mark.parametrize("kind", ["down", "slow"])
def test_redis_down_or_slow_costs_at_most_one_timeout_not_one_per_message(
    settings, db, redis_client, blackhole, kind
):
    port = closed_port() if kind == "down" else blackhole
    storage = storage_at(settings, db, port)
    screen, _ = screen_on(storage, [FAIL] * 8)
    started = time.perf_counter()
    cards = [screen.screen(NOT_BOOKING, session_id="s1").card for _ in range(8)]
    elapsed = time.perf_counter() - started
    assert cards == ["full"] * 8
    # the first call(s) pay up to the fixed timeout; the failure window then skips Redis
    assert elapsed < REDIS_TIMEOUT_S * 12 + 1.0
    storage.flush()


def test_a_redis_call_to_a_hung_server_raises_within_the_fixed_timeout(settings, blackhole):
    redis = make_prescreen_redis(
        settings.model_copy(update={"redis_url": f"redis://127.0.0.1:{blackhole}/0"})
    )
    state = RedisPrescreenState(redis)
    started = time.perf_counter()
    with pytest.raises(Exception):  # noqa: B017  (a timeout error)
        state.first_unscreened("h1")
    assert time.perf_counter() - started < REDIS_TIMEOUT_S * 5


# ------------------------------------------ rule 9: two processes agree through Redis


def run_worker(settings, session: str, failures: int) -> dict:
    proc = subprocess.run(
        [
            sys.executable, "-m", "tests.prescreen_worker",
            settings.redis_url, settings.database_url, session, str(failures),
        ],
        capture_output=True, text=True, timeout=60, check=False, cwd=BACKEND_DIR,
    )  # fmt: skip
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_two_processes_agree_on_the_breaker_and_the_full_card_list(settings, db, redis_client):
    out = run_worker(settings, "session-x", 3)  # the other process opens the breaker
    assert out["cards"] == ["full", "reminder", "reminder"]
    parent = shared(settings, db)
    screen, classifier = screen_on(parent, [False, False])
    mine = screen.screen(NOT_BOOKING, session_id="session-x")
    assert classifier.texts == []  # the breaker the worker opened is open here too
    assert mine.card == "reminder"  # X already saw the full card, in the other process
    other = screen.screen(NOT_BOOKING, session_id="session-y")
    assert other.card == "full"
    assert redis_client.zcard("prescreen:seen") == 2


def test_two_processes_agree_in_the_other_direction_and_share_one_outage_row(
    settings, db, redis_client
):
    parent = shared(settings, db)
    screen, _ = screen_on(parent, [FAIL] * 3)
    first = [screen.screen(NOT_BOOKING, session_id="session-x").card for _ in range(3)]
    assert first == ["full", "reminder", "reminder"]
    parent.flush()
    out = run_worker(settings, "session-x", 1)  # the worker: breaker open, X already seen
    assert out["cards"] == ["reminder"]
    out = run_worker(settings, "session-z", 1)
    assert out["cards"] == ["full"]
    assert [(r[0], r[3]) for r in rows(db)] == [("urgent_classifier_outage", 5)]


# ------------------------------------- PostgreSQL decides whether an outage is open, not Redis


def test_a_flushed_redis_mid_outage_does_not_leave_the_row_open_or_hide_the_next_outage(
    settings, db, redis_client
):
    alerts = RecordingAlerts()
    storage = shared(settings, db)
    screen, _ = screen_on(storage, [FAIL, False, FAIL], alerts)
    screen.screen(NOT_BOOKING, session_id="s1")
    redis_client.flushall()
    screen.screen(NOT_BOOKING, session_id="s1")  # the classifier recovers
    screen.screen(NOT_BOOKING, session_id="s1")  # and a new outage starts
    storage.flush()
    assert [(r[2] is not None) for r in rows(db)] == [True, False]
    assert alerts.names == ["urgent_classifier_outage"] * 2


def test_redis_down_through_the_whole_outage_still_opens_and_closes_the_row(
    settings, db, redis_client
):
    alerts = RecordingAlerts()
    storage = storage_at(settings, db, closed_port())
    screen, _ = screen_on(storage, [FAIL, False, FAIL], alerts)
    for _ in range(3):
        screen.screen(NOT_BOOKING, session_id="s1")
    storage.flush()
    [first, second] = rows(db)
    assert first[2] is not None and first[3] == 1 and second[2] is None
    assert alerts.names == ["urgent_classifier_outage"] * 2


def test_one_worker_opens_another_recovers_and_a_new_outage_alerts_and_inserts_a_row(
    settings, db, redis_client
):
    alerts_a, alerts_b = RecordingAlerts(), RecordingAlerts()
    a, b = shared(settings, db), shared(settings, db)
    screen_a, _ = screen_on(a, [FAIL, FAIL], alerts_a)
    screen_b, _ = screen_on(b, [False], alerts_b)
    screen_a.screen(NOT_BOOKING, session_id="s1")
    a.flush()  # the first outage has landed before B recovers
    screen_b.screen(NOT_BOOKING, session_id="s2")  # B recovers; A never saw a success
    b.flush()  # and the close has landed before A's next outage
    screen_a.screen(NOT_BOOKING, session_id="s1")  # a new outage seen by A
    a.flush()
    assert [(r[2] is not None) for r in rows(db)] == [True, False]


# ---------------- a late or out-of-order open or close loses no record and leaves none open

T0 = NOW
T1 = NOW + timedelta(seconds=10)
T2 = NOW + timedelta(seconds=20)


def writer_pair(db):
    return PgOutageWriter(db), PgOutageWriter(db)


def test_a_close_that_lands_before_its_open_leaves_the_outage_closed(db):
    a, b = writer_pair(db)
    b.close(T1)  # worker B's recovery reaches Postgres first
    b.flush()
    a.open(T0)  # worker A's earlier open arrives late
    a.flush()
    assert [(r[1], r[2]) for r in rows(db)] == [(T0, T1)]


def test_a_late_open_is_not_doubled_when_its_outage_was_already_recorded_and_closed(db):
    a, b = writer_pair(db)
    a.open(T0)
    a.flush()
    b.close(T1)
    b.flush()
    b.open(T0 + timedelta(seconds=1))  # another worker's late open of the same outage
    b.flush()
    assert [(r[1], r[2]) for r in rows(db)] == [(T0, T1)]


def test_a_second_open_that_lands_before_the_earlier_close_still_records_its_outage(db):
    a, b = writer_pair(db)
    a.open(T0)
    a.flush()
    a.open(T2)  # the new outage's open arrives while the old row still looks open
    a.flush()
    b.close(T1)  # the earlier close, late
    b.flush()
    got = [(r[1], r[2]) for r in rows(db)]
    assert got == [(T0, T1), (T2, None)]


def test_a_close_does_not_end_an_outage_that_started_after_it(db):
    a, b = writer_pair(db)
    a.open(T2)
    a.flush()
    b.close(T1)
    b.flush()
    assert [(r[1], r[2]) for r in rows(db)] == [(T2, None)]


def test_a_skipped_open_of_the_same_outage_does_not_create_a_row_on_close(db):
    a, b = writer_pair(db)
    a.open(T0)
    a.flush()
    b.open(T0 + timedelta(seconds=1))
    b.flush()
    a.close(T1)
    a.flush()
    assert [(r[1], r[2]) for r in rows(db)] == [(T0, T1)]


def test_affected_sessions_stay_readable_after_recovery_and_are_cleared_at_the_next_outage(
    settings, db, redis_client
):
    storage = shared(settings, db)
    screen, _ = screen_on(storage, [FAIL, False, FAIL])
    screen.screen(NOT_BOOKING, session_id="s1")
    storage.flush()
    [first_outage] = storage.affected_sessions()
    screen.screen(NOT_BOOKING, session_id="s2")  # recovery
    storage.flush()
    assert storage.affected_sessions() == [first_outage]
    screen.screen(NOT_BOOKING, session_id="s3")  # a new outage opens
    storage.flush()
    [second_outage] = storage.affected_sessions()
    assert second_outage != first_outage


def test_alerts_from_two_processes_in_one_outage_share_an_id_and_a_new_outage_gets_another(
    settings, db, redis_client
):
    alerts = [RecordingAlerts() for _ in range(3)]
    a, b, c, d = (shared(settings, db) for _ in range(4))
    screen_a, _ = screen_on(a, [FAIL], alerts[0], FakeClock(NOW))
    screen_c, _ = screen_on(c, [FAIL], alerts[1], FakeClock(NOW + timedelta(seconds=2)))
    screen_a.screen(NOT_BOOKING, session_id="s1")
    screen_c.screen(NOT_BOOKING, session_id="s2")
    screen_b, _ = screen_on(b, [False], RecordingAlerts())
    screen_b.screen(NOT_BOOKING, session_id="s3")  # recovery
    for storage in (a, b, c):
        storage.flush()
    screen_d, _ = screen_on(d, [FAIL], alerts[2], FakeClock(NOW + timedelta(minutes=10)))
    screen_d.screen(NOT_BOOKING, session_id="s4")
    [first], [second], [third] = (x.outage_ids for x in alerts)
    assert first == second and not first.startswith("local:")
    assert third != first and not third.startswith("local:")


def test_redis_down_gives_a_local_marked_alert_id_and_the_message_still_flows(
    settings, db, redis_client
):
    alerts = RecordingAlerts()
    storage = storage_at(settings, db, closed_port())
    screen, _ = screen_on(storage, [FAIL], alerts)
    screen.screen(NOT_BOOKING, session_id="s1")
    assert alerts.names == ["urgent_classifier_outage"]
    assert alerts.outage_ids[0].startswith("local:")
    storage.flush()  # no background write may still run when the database is reset


def test_an_earlier_open_behind_a_later_outages_open_row_is_recorded_closed(db):
    a, b = writer_pair(db)
    b.open(T2)
    b.flush()
    a.open(T0)
    a.flush()
    a.close(T1)
    a.flush()
    assert [(r[1], r[2]) for r in rows(db)] == [(T2, None), (T0, T1)]
