"""The pre-screen's runtime state sits behind a storage seam (issue #118).

URG-14 to URG-19 and the NFR-09 to NFR-15 / PRV-09 behaviour stay as they were. What is new:
the breaker, the "already saw the full card" list and the outage record go through a storage
object the backend supplies, and a storage failure never changes what the patient is shown.
"""

import time
from datetime import UTC, datetime

from assistant.clock import FakeClock
from assistant.prescreen import (
    BranchContact,
    FallbackStorage,
    InMemoryStorage,
    PreScreen,
    PrescreenConfig,
    RecordingAlerts,
    ScriptedClassifier,
)

START = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)
BRANCHES = [BranchContact("branch-1", "Riverside Branch", "+91 00000 00101")]
NOT_BOOKING = "What are your timings on Sunday"
FAST = PrescreenConfig(classifier_timeout_s=0.05)
FAIL = ConnectionError("classifier down")


class SharedStorage(InMemoryStorage):
    """Stands in for Redis: one object that several PreScreen instances share."""

    def __init__(self) -> None:
        super().__init__()
        self.outage_open = False
        self.log: list[tuple] = []

    def open_outage(self, now):
        self.log.append(("open", now))
        opened = not self.outage_open
        self.outage_open = True
        return opened

    def close_outage(self, now):
        self.log.append(("close", now))
        self.outage_open = False

    def add_unscreened(self, session_hash, now, card):
        self.log.append(("unscreened", session_hash, now, card))
        super().add_unscreened(session_hash, now, card)


class DownStorage:
    """Every call fails, as an unreachable Redis does. Counts the calls."""

    def __init__(self, delay_s: float = 0.0) -> None:
        self.calls = 0
        self._delay_s = delay_s

    def open_outage(self, now):
        return None  # the outage side swallows Redis errors itself and never raises

    def close_outage(self, now):
        return None

    def add_unscreened(self, session_hash, now, card):
        return None

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls += 1
            time.sleep(self._delay_s)
            raise ConnectionError("redis unreachable")

        return call


def build(script, storage, clock=None, alerts=None):
    clock = clock or FakeClock(START)
    alerts = alerts if alerts is not None else RecordingAlerts()
    classifier = ScriptedClassifier(script)
    screen = PreScreen(
        classifier, clock, BRANCHES, config=FAST, alerts=alerts, storage=storage,
        hash_session=lambda s: f"h:{s}",
    )  # fmt: skip
    return screen, classifier, clock, alerts


# --- rule 1: the keyword check never touches storage


def test_the_keyword_stage_and_the_booking_skip_never_touch_storage():
    storage = DownStorage()
    screen, classifier, *_ = build([], storage)
    assert screen.screen("I have chest pain", session_id="s1").urgent
    assert not screen.screen("I want to book an appointment", session_id="s1").urgent
    assert storage.calls == 0 and classifier.texts == []


# --- rules 2, 3, 8: storage down, the patient is still screened


def test_urg_21_with_storage_down_the_message_is_screened_and_the_full_card_shows_every_time():
    storage = DownStorage()
    screen, classifier, _, alerts = build([FAIL, FAIL, FAIL, FAIL, FAIL], storage)
    cards = [screen.screen(NOT_BOOKING, session_id="s1") for _ in range(5)]
    assert [r.card for r in cards] == ["full"] * 5  # never the reminder
    assert all(r.unscreened and not r.urgent for r in cards)
    assert all("Riverside Branch" in r.notice for r in cards)
    assert alerts.names == ["urgent_classifier_outage"]  # still once per outage
    # The in-process breaker took over: three failures opened it, so the classifier ran 3 times.
    assert len(classifier.texts) == 3
    # And a screened-urgent message is still caught.
    urgent_screen, *_ = build([True], DownStorage())
    assert urgent_screen.screen("My father's lips are turning blue", session_id="s2").urgent


def test_with_storage_down_a_healthy_classifier_still_answers():
    screen, *_ = build([False, True], DownStorage())
    assert not screen.screen(NOT_BOOKING, session_id="s").urgent
    assert screen.screen("My father's lips are turning blue", session_id="s").urgent


def test_a_slow_failing_storage_is_tried_once_then_skipped_for_a_while():
    storage = DownStorage(delay_s=0.2)
    clock_now = [100.0]
    fallback = FallbackStorage(
        storage, InMemoryStorage(), retry_after_s=30, monotonic=lambda: clock_now[0]
    )
    screen, *_ = build([FAIL] * 6, fallback)
    started = time.perf_counter()
    for _ in range(6):
        screen.screen(NOT_BOOKING, session_id="s")
    elapsed = time.perf_counter() - started
    calls_when_skipping = storage.calls
    assert calls_when_skipping <= 2 and elapsed < 1.0  # not 6 x calls x 0.2 s
    clock_now[0] += 31  # the skip window is over: storage is tried again
    screen.screen(NOT_BOOKING, session_id="s")
    assert storage.calls > calls_when_skipping


# --- rule 9 (in one process): shared state agrees between instances


def test_the_breaker_and_the_seen_list_are_shared_between_prescreen_instances():
    storage, clock = SharedStorage(), FakeClock(START)
    first, c1, *_ = build([FAIL, FAIL, FAIL], storage, clock)
    for _ in range(3):
        first.screen(NOT_BOOKING, session_id="s1")
    second, c2, *_ = build(
        [False], storage, clock
    )  # a different worker, nothing in common but storage
    result = second.screen(NOT_BOOKING, session_id="s1")
    assert c2.texts == []  # the breaker the first one opened is open here too
    assert result.unscreened and result.card == "reminder"  # s1 already saw the full card
    assert second.screen(NOT_BOOKING, session_id="s2").card == "full"
    clock.advance(seconds=61)  # the probe goes through whichever worker asks first
    assert second.screen(NOT_BOOKING, session_id="s1").unscreened is False


def test_one_alert_per_outage_across_workers():
    storage, clock = SharedStorage(), FakeClock(START)
    alerts = RecordingAlerts()
    one, *_ = build([FAIL], storage, clock, alerts)
    two, *_ = build([FAIL], storage, clock, alerts)
    one.screen(NOT_BOOKING, session_id="a")
    two.screen(NOT_BOOKING, session_id="b")
    assert alerts.names == ["urgent_classifier_outage"]


# --- rule 5: what storage is given is content-free


def test_storage_only_ever_sees_hashed_ids_and_cards_never_text_or_raw_session_ids():
    storage = SharedStorage()
    screen, *_ = build([FAIL, FAIL], storage)
    screen.screen("zzqx-sentinel timings please", session_id="raw-session-7")
    screen.screen("zzqx-sentinel timings please", session_id="raw-session-7")
    blob = repr(storage.log) + repr(storage.affected_sessions())
    assert "zzqx" not in blob
    assert "h:raw-session-7" in blob
    assert blob.replace("h:raw-session-7", "").count("raw-session-7") == 0  # only the hash
    assert [e[3] for e in storage.log if e[0] == "unscreened"] == ["full", "reminder"]


# --- review: one long-lived FallbackStorage spans requests (a PreScreen is built per request)


def test_a_hung_storage_is_skipped_and_the_breaker_and_alert_span_per_request_prescreens():
    storage = DownStorage(delay_s=0.05)
    now = [100.0]
    fallback = FallbackStorage(storage, retry_after_s=30, monotonic=lambda: now[0])
    clock, alerts = FakeClock(START), RecordingAlerts()
    classifier = ScriptedClassifier([FAIL] * 6)
    for _ in range(5):
        screen = PreScreen(
            classifier, clock, BRANCHES, config=FAST, alerts=alerts, storage=fallback,
            hash_session=lambda s: f"h:{s}",
        )  # fmt: skip
        screen.screen(NOT_BOOKING, session_id="s1")
    calls_after_first_window = storage.calls
    assert calls_after_first_window == 1  # one timeout, then skipped for the window
    assert len(classifier.texts) == 3  # local breaker reached its threshold
    assert alerts.names == ["urgent_classifier_outage"]  # not re-fired per request
    assert [i.startswith("local:") for i in alerts.outage_ids] == [True]  # Redis was out


def test_healthy_messages_do_not_write_to_storage():
    storage = SharedStorage()
    screen, *_ = build([False, False, False], storage)
    for _ in range(3):
        screen.screen(NOT_BOOKING, session_id="s1")
    assert [e for e in storage.log if e[0] in ("open", "unscreened")] == []
