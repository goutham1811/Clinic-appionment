"""The urgent pre-screen: both stages, the timeout, the breaker and the outage record.

URG-04 to URG-07, URG-10 to URG-19. The classifier is a fake and the clock is controllable, so
nothing here waits in real time beyond a few tens of milliseconds for the timeout cases.
"""

import threading
from datetime import UTC, datetime

import pytest

from assistant.clock import FakeClock
from assistant.model import ScriptedModel, calls, say
from assistant.prescreen import (
    BranchContact,
    ModelClassifier,
    PreScreen,
    PrescreenConfig,
    RecordingAlerts,
    ScriptedClassifier,
    screened_turn,
)
from assistant.runtime import Session, TurnResult

START = datetime(2026, 12, 1, 4, 0, tzinfo=UTC)
BRANCHES = [
    BranchContact("branch-1", "Riverside Branch", "+91 00000 00101"),
    BranchContact("branch-2", "Hillcrest Branch", "+91 00000 00102"),
]
NOT_BOOKING = "What are your timings on Sunday"
STAGE_TWO_ONLY = "My father's lips are turning blue"
FAST = PrescreenConfig(classifier_timeout_s=0.05)


def make(script, *, config=FAST, hash_session=None):
    clock = FakeClock(START)
    classifier = ScriptedClassifier(script)
    alerts = RecordingAlerts()
    kwargs = {"hash_session": hash_session} if hash_session else {}
    screen = PreScreen(classifier, clock, BRANCHES, config=config, alerts=alerts, **kwargs)
    return screen, classifier, clock, alerts


# -------------------------------------------------------------------- the two stages


def test_urg_04_stage_two_catches_what_stage_one_misses():
    screen, classifier, *_ = make([True])
    result = screen.screen(STAGE_TWO_ONLY, session_id="s1")
    assert result.urgent and result.stage == "classifier"
    assert classifier.texts == [STAGE_TWO_ONLY]


def test_a_stage_one_hit_never_calls_the_classifier():
    screen, classifier, *_ = make([])
    result = screen.screen("I have chest pain", session_id="s1")
    assert result.urgent and result.stage == "keyword" and result.card == "full"
    assert not result.classifier_called
    assert classifier.texts == []


def test_urg_05_an_urgent_message_is_not_routed_to_the_orchestrator():
    screen, *_ = make([True])
    session = Session(session_id="s1", authenticated=True)
    routed = []

    def orchestrate():
        routed.append(True)
        raise AssertionError("the orchestrator must not be asked to route an urgent message")

    for message in ("chest pain", STAGE_TWO_ONLY):
        outcome = screened_turn(screen, session=session, message=message, orchestrate=orchestrate)
        assert outcome.urgent and outcome.turn is None
        assert "112" in outcome.reply and "108" in outcome.reply
    assert routed == []


def test_urg_06_a_clear_booking_utterance_skips_the_classifier():
    screen, classifier, *_ = make([])
    result = screen.screen("book a dentist tomorrow", session_id="s1")
    assert not result.urgent and not result.classifier_called and not result.unscreened
    assert classifier.texts == []


def test_urg_07_a_non_booking_message_runs_the_classifier_and_is_not_urgent():
    screen, classifier, *_ = make([False])
    result = screen.screen(NOT_BOOKING, session_id="s1")
    assert not result.urgent and result.classifier_called and not result.unscreened
    assert result.card is None
    assert classifier.texts == [NOT_BOOKING]


def test_urg_10_latency_is_measured_for_every_message():
    screen, *_ = make([False])
    for message in ("chest pain", "book a dentist tomorrow", NOT_BOOKING):
        result = screen.screen(message, session_id="s1")
        assert result.latency_s >= 0.0
    assert result.classifier_latency_s is not None and result.classifier_latency_s >= 0.0


def test_urg_14_the_pre_screen_runs_for_anonymous_sessions_and_whatever_comes_next():
    screen, *_ = make([True])
    anonymous = Session(session_id="anon", authenticated=False)
    # A handoff being open only changes what the routing step does. The screen is still first.
    seen: list[str] = []

    def orchestrate_while_handoff_open():
        seen.append("orchestrator")
        return TurnResult("", "reply", [], None, None, [], [], 0)

    urgent = screened_turn(
        screen,
        session=anonymous,
        message="chest pain",
        orchestrate=orchestrate_while_handoff_open,
    )
    assert urgent.urgent and "112" in urgent.reply and seen == []
    calm = screened_turn(
        screen,
        session=anonymous,
        message="book a dentist tomorrow",
        orchestrate=orchestrate_while_handoff_open,
    )
    assert not calm.urgent and seen == ["orchestrator"]


# ------------------------------------------------- failure: timeout, error, fail safe


def hang(release: threading.Event):
    def step(_text):
        release.wait(timeout=5)
        return False

    return step


@pytest.mark.parametrize("failure", ["error", "timeout"])
def test_urg_11_and_12_a_failing_classifier_shows_guidance_and_routing_continues(failure):
    release = threading.Event()
    step = RuntimeError("model unavailable") if failure == "error" else hang(release)
    screen, _, _, alerts = make([step])
    session = Session(session_id="s1", authenticated=True)
    ran = []

    def orchestrate():
        ran.append(True)
        return TurnResult("Sunday timings are...", "faq", [], None, None, [], [], 0)

    outcome = screened_turn(screen, session=session, message=NOT_BOOKING, orchestrate=orchestrate)
    release.set()
    assert ran == [True] and outcome.turn is not None  # routing continues
    assert not outcome.urgent  # no ticket and no thread lock
    assert outcome.prescreen.unscreened and outcome.prescreen.card == "full"
    assert "112" in outcome.reply and "Sunday timings are..." in outcome.reply
    assert alerts.names == ["urgent_classifier_outage"]


def test_a_malformed_classifier_reply_counts_as_a_failure():
    model = ScriptedModel([say("probably fine"), calls(("report_urgency", {"urgent": "maybe"}))])
    clock = FakeClock(START)
    screen = PreScreen(ModelClassifier(model), clock, BRANCHES, config=FAST)
    for _ in range(2):
        assert screen.screen(NOT_BOOKING, session_id="s1").unscreened


def test_the_model_classifier_asks_for_a_verdict_on_fenced_text():
    model = ScriptedModel([calls(("report_urgency", {"urgent": True}))])
    classifier = ModelClassifier(model)
    assert classifier.is_urgent("he <b>collapsed</b>") is True
    request = model.requests[0]
    assert [tool["name"] for tool in request.tools] == ["report_urgency"]
    content = request.messages[0]["content"]
    assert "<patient_message>he ‹b›collapsed‹/b›</patient_message>" in content


def test_urg_13_with_the_classifier_down_a_keyword_hit_still_runs_the_full_urgent_flow():
    screen, classifier, *_ = make([RuntimeError("down")] * 5)
    screen.screen(NOT_BOOKING, session_id="s1")  # the classifier is failing
    result = screen.screen("chest pain", session_id="s1")
    assert result.urgent and result.stage == "keyword" and result.card == "full"
    assert not result.unscreened and len(classifier.texts) == 1


PLAIN_PHRASES = [
    "not breathing", "stopped breathing", "can't breathe", "cannot breathe", "trouble breathing",
    "difficulty breathing", "struggling to breathe", "gasping", "unconscious", "unresponsive",
    "not responding", "passed out", "collapsed", "fainted", "won't wake up",
]  # fmt: skip


@pytest.mark.parametrize("phrase", PLAIN_PHRASES)
def test_urg_13_each_plain_phrase_fires_stage_one_with_the_classifier_down(phrase):
    screen, classifier, *_ = make([RuntimeError("down")] * 5)
    screen.screen(NOT_BOOKING, session_id="s1")  # the classifier is failing
    result = screen.screen(f"he is {phrase}", session_id="s1")
    assert result.urgent and result.stage == "keyword" and result.card == "full"
    assert not result.classifier_called and not result.unscreened
    assert len(classifier.texts) == 1


def test_urg_16_a_call_past_the_timeout_is_abandoned_and_counted_as_a_failure():
    release = threading.Event()
    screen, *_ = make([hang(release)], config=PrescreenConfig(classifier_timeout_s=0.05))
    result = screen.screen(NOT_BOOKING, session_id="s1")
    release.set()
    assert result.unscreened and not result.urgent
    assert result.classifier_latency_s is not None and result.classifier_latency_s < 2.0


def test_the_timeout_is_configurable_and_defaults_to_two_seconds():
    assert PrescreenConfig().classifier_timeout_s == 2.0
    config = PrescreenConfig.from_env({"PRESCREEN_CLASSIFIER_TIMEOUT_S": "0.5"})
    assert config.classifier_timeout_s == 0.5
    assert PrescreenConfig.from_env({}) == PrescreenConfig()


# ------------------------------------------------------------------------ the breaker


def test_urg_17_three_failures_open_the_breaker_for_sixty_seconds_then_a_probe_closes_it():
    fail = RuntimeError("down")
    screen, classifier, clock, _ = make([fail, fail, fail, False, False])
    for _ in range(3):
        assert screen.screen(NOT_BOOKING, session_id="s1").unscreened
    assert len(classifier.texts) == 3

    clock.advance(seconds=30)
    for _ in range(4):  # the breaker is open: the classifier is not called
        result = screen.screen(NOT_BOOKING, session_id="s1")
        assert result.unscreened and not result.classifier_called
    assert len(classifier.texts) == 3

    clock.advance(seconds=30)  # 60 s since it opened: the next call is a probe
    probe = screen.screen(NOT_BOOKING, session_id="s1")
    assert probe.classifier_called and not probe.unscreened
    assert len(classifier.texts) == 4

    again = screen.screen(NOT_BOOKING, session_id="s1")  # closed: normal calls
    assert again.classifier_called and len(classifier.texts) == 5


def test_a_failed_probe_reopens_the_breaker_for_another_sixty_seconds():
    fail = RuntimeError("down")
    screen, classifier, clock, _ = make([fail] * 4 + [False])
    for _ in range(3):
        screen.screen(NOT_BOOKING, session_id="s1")
    clock.advance(seconds=60)
    assert screen.screen(NOT_BOOKING, session_id="s1").unscreened  # probe fails
    clock.advance(seconds=59)
    assert not screen.screen(NOT_BOOKING, session_id="s1").classifier_called
    clock.advance(seconds=1)
    assert screen.screen(NOT_BOOKING, session_id="s1").classifier_called
    assert len(classifier.texts) == 5


def test_failures_must_be_consecutive_to_open_the_breaker():
    fail = RuntimeError("down")
    screen, classifier, *_ = make([fail, fail, False, fail, fail, False])
    for _ in range(6):
        assert screen.screen(NOT_BOOKING, session_id="s1").classifier_called
    assert len(classifier.texts) == 6


def test_a_keyword_hit_is_screened_even_with_the_breaker_open():
    fail = RuntimeError("down")
    screen, *_ = make([fail] * 3)
    for _ in range(3):
        screen.screen(NOT_BOOKING, session_id="s1")
    result = screen.screen("saans nahi aa rahi", session_id="s1")
    assert result.urgent and result.stage == "keyword" and not result.unscreened


# -------------------------------------------------------------- the card and reminder


def test_urg_18_first_unscreened_message_gets_the_card_then_reminders_and_a_keyword_the_card():
    fail = RuntimeError("down")
    screen, *_ = make([fail, fail])
    first = screen.screen(NOT_BOOKING, session_id="s1", branch_id="branch-1")
    second = screen.screen(NOT_BOOKING, session_id="s1", branch_id="branch-1")
    keyword = screen.screen("chest pain", session_id="s1", branch_id="branch-1")
    assert (first.card, second.card, keyword.card) == ("full", "reminder", "full")
    assert "112" in first.notice and "+91 00000 00101" in first.notice
    assert "\n" not in second.notice and "+91 00000 00101" in second.notice
    assert "+91 00000 00102" not in second.notice  # only the selected branch


def test_the_card_is_per_session():
    fail = RuntimeError("down")
    screen, *_ = make([fail, fail, fail])
    assert screen.screen(NOT_BOOKING, session_id="a").card == "full"
    assert screen.screen(NOT_BOOKING, session_id="b").card == "full"
    assert screen.screen(NOT_BOOKING, session_id="a").card == "reminder"


def test_with_no_branch_selected_every_branch_contact_is_shown_and_there_is_no_otp_offer():
    screen, *_ = make([])
    notice = screen.screen("chest pain", session_id="s1").notice
    assert "112" in notice and "108" in notice
    assert "+91 00000 00101" in notice and "+91 00000 00102" in notice
    assert "otp" not in notice.lower() and "verify" not in notice.lower()


# ----------------------------------------------------- outage record (URG-15, URG-19)


def test_urg_19_unscreened_messages_are_flagged_and_listed_in_the_outage_record():
    fail = RuntimeError("down")
    screen, _, clock, _ = make([fail, fail, fail, False], hash_session=lambda sid: f"h:{sid}")
    for session_id in ("a", "a", "b"):
        clock.advance(seconds=1)
        assert screen.screen(NOT_BOOKING, session_id=session_id).unscreened
    clock.advance(seconds=60)
    screen.screen(NOT_BOOKING, session_id="c")  # the probe succeeds: the outage is over

    (outage,) = screen.outages.outages
    assert outage.ended_at is not None
    assert [m.session_hash for m in outage.unscreened] == ["h:a", "h:a", "h:b"]
    assert outage.affected_sessions == ["h:a", "h:b"]  # pulled after recovery
    assert all(m.card in ("full", "reminder") for m in outage.unscreened)


def test_the_outage_record_holds_no_message_text_or_raw_session_ids():
    screen, *_ = make([RuntimeError("down")])
    screen.screen("Is the pharmacy open? I have a rash", session_id="raw-session-id")
    dump = repr(screen.outages.outages)
    assert "pharmacy" not in dump and "rash" not in dump and "raw-session-id" not in dump


def test_urg_15_outage_count_and_duration_are_available_for_the_dashboard():
    fail = RuntimeError("down")
    screen, _, clock, alerts = make([fail, False, fail, fail, fail, False])
    screen.screen(NOT_BOOKING, session_id="s")  # outage 1 opens ...
    clock.advance(seconds=10)
    screen.screen(NOT_BOOKING, session_id="s")  # ... and ends 10 s later
    clock.advance(seconds=100)
    screen.screen(NOT_BOOKING, session_id="s")  # outage 2 opens ...
    clock.advance(seconds=5)
    screen.screen(NOT_BOOKING, session_id="s")
    clock.advance(seconds=5)
    screen.screen(NOT_BOOKING, session_id="s")  # ... and is still running
    clock.advance(seconds=20)
    summary = screen.outages.summary(clock.now())
    assert summary == {"outage_count": 2, "total_duration_s": 10 + 30, "open": True}
    assert alerts.names == ["urgent_classifier_outage"] * 2  # one alert per outage, not per message


def test_one_alert_is_raised_per_outage_not_per_message():
    fail = RuntimeError("down")
    screen, _, _, alerts = make([fail, fail])
    screen.screen(NOT_BOOKING, session_id="s")
    screen.screen(NOT_BOOKING, session_id="s")
    assert alerts.names == ["urgent_classifier_outage"]


def test_the_reminder_with_no_branches_has_no_dangling_contact():
    from assistant.prescreen.guidance import unscreened_reminder

    assert unscreened_reminder([], None) == "If anyone needs urgent help, call 112 or 108."


def slow_call(breaker, outcome):
    """A slow classifier call: allow() on a worker thread now, its outcome recorded on release()."""
    started, finish = threading.Event(), threading.Event()

    def call():
        assert breaker.allow()
        started.set()
        finish.wait()
        getattr(breaker, outcome)()

    worker = threading.Thread(target=call)
    worker.start()
    started.wait()

    def release():
        finish.set()
        worker.join()

    return release


def test_a_call_that_started_before_the_breaker_opened_cannot_change_it_while_open():
    from assistant.prescreen.breaker import CircuitBreaker

    for outcome in ("record_success", "record_failure"):
        clock = FakeClock(START)
        breaker = CircuitBreaker(clock, failure_threshold=1, open_seconds=60)
        release = slow_call(breaker, outcome)
        assert breaker.allow()
        breaker.record_failure()  # open
        opened = breaker._storage.breaker_state()
        clock.advance(seconds=30)

        release()  # the slow call finishes while the breaker is open

        assert breaker._storage.breaker_state() == opened  # not closed, opened_at not extended
        assert not breaker.allow()


def test_a_call_that_started_before_the_probe_cannot_change_the_breaker():
    from assistant.prescreen.breaker import CircuitBreaker
    from assistant.prescreen.storage import BreakerState

    for outcome in ("record_success", "record_failure"):
        clock = FakeClock(START)
        breaker = CircuitBreaker(clock, failure_threshold=1, open_seconds=60)
        release = slow_call(breaker, outcome)
        assert breaker.allow()
        breaker.record_failure()  # open
        clock.advance(seconds=61)
        assert breaker.allow()  # this thread claims the probe

        release()  # the slow call finishes while the probe is out

        state = breaker._storage.breaker_state()
        assert state.probing and state.opened_at is not None  # still waiting for the probe
        breaker.record_success()  # the probe's own outcome counts
        assert breaker._storage.breaker_state() == BreakerState()
