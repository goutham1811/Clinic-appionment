"""NFR-08: a booking, a reschedule and a cancel each finish in under 2 minutes (plan A.8).

The timer and the budgets are proved here on the scripted model. The real number needs the
production model and is measured by a live run that reuses ``assistant.nfr08``
(docs/nfr08-timing.md).
"""

import os
from pathlib import Path

import pytest

from assistant.nfr08 import (
    TARGET_SECONDS,
    Budget,
    Confirm,
    ConfirmOutcome,
    Journey,
    JourneyTimer,
    Say,
    TurnOutcome,
    format_report,
    run_journey,
)

from .nfr08_scripted import BOOKING, CANCEL, JOURNEYS, RESCHEDULE, run_all


class FakeTime:
    def __init__(self):
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def test_nfr_08_the_timer_adds_only_timed_steps_and_never_the_gaps_between_them():
    clock = FakeTime()
    timer = JourneyTimer(now=clock)

    clock.t += 30  # the patient types: not counted
    with timer.step("turn"):
        clock.t += 4
    clock.t += 45  # the patient reads and thinks: not counted
    with timer.step("click"):
        clock.t += 1.5

    assert (timer.turns, timer.clicks) == (1, 1)
    assert timer.elapsed_s == pytest.approx(5.5)


def test_nfr_08_steps_do_not_overlap():
    timer = JourneyTimer(now=FakeTime())
    with timer.step("turn"), pytest.raises(RuntimeError):
        with timer.step("click"):
            pass


class SlowDriver:
    """A driver whose every step takes ``seconds`` on the fake clock."""

    def __init__(self, clock: FakeTime, seconds: float, *, confirms: bool = True):
        self.clock, self.seconds, self.confirms = clock, seconds, confirms

    def send(self, message: str) -> TurnOutcome:
        self.clock.t += self.seconds
        return TurnOutcome("reply", "card-1")

    def confirm(self, pending_id: str) -> ConfirmOutcome:
        self.clock.t += self.seconds
        return ConfirmOutcome(self.confirms, "done")


def test_nfr_08_typing_time_is_excluded_from_the_result():
    clock = FakeTime()
    journey = Journey("booking", (Say("x" * 500), Confirm()), Budget(1, 1))
    waited: list[float] = []

    def pause(seconds: float) -> None:  # a live run waits out typing time here
        waited.append(seconds)
        clock.t += seconds

    result = run_journey(journey, SlowDriver(clock, 10), now=clock, pause=pause)

    assert waited == [100.0]  # 500 characters at 5 per second
    assert result.typing_excluded_s == 100.0
    assert result.elapsed_s == pytest.approx(20.0)  # 100 s of typing is not in it
    assert result.passed


def test_nfr_08_a_journey_at_or_over_two_minutes_fails():
    clock = FakeTime()
    journey = Journey("cancel", (Say("cancel it"), Confirm()), Budget(1, 1))

    result = run_journey(journey, SlowDriver(clock, 60), now=clock)

    assert result.elapsed_s == pytest.approx(TARGET_SECONDS)
    assert not result.passed and "elapsed" in result.problems[0]


def test_nfr_08_a_journey_that_never_confirms_fails():
    clock = FakeTime()
    journey = Journey("cancel", (Say("cancel it"), Confirm()), Budget(1, 1))

    result = run_journey(journey, SlowDriver(clock, 1, confirms=False), now=clock)

    assert not result.passed and result.problems == ["not confirmed"]


def test_nfr_08_a_journey_with_no_card_to_confirm_fails_without_a_click():
    class NoCard(SlowDriver):
        def send(self, message: str) -> TurnOutcome:
            return TurnOutcome("Which time?", None)

    journey = Journey("booking", (Say("book"), Confirm()), Budget(2, 1))

    result = run_journey(journey, NoCard(FakeTime(), 1))

    assert result.clicks == 0 and not result.passed


def test_nfr_08_extra_turns_or_clicks_break_the_budget():
    clock = FakeTime()
    journey = Journey("booking", (Say("a"), Say("b"), Say("c"), Confirm()), Budget(2, 1))

    result = run_journey(journey, SlowDriver(clock, 1), now=clock)

    assert result.problems == ["turns 3 > 2"]


# ------------------------------------------------------- the scripted run: turn and click budgets


@pytest.mark.parametrize("journey", JOURNEYS, ids=lambda j: j.name)
def test_nfr_08_each_journey_confirms_within_its_turn_and_click_budget(journey):
    from .nfr08_scripted import ScriptedDriver

    result = run_journey(journey, ScriptedDriver(journey.name))

    assert result.confirmed, "the journey must end in a confirmed result, by the Confirm button"
    assert result.problems == []
    assert result.turns <= journey.budget.max_turns
    assert result.clicks <= journey.budget.max_clicks
    assert result.elapsed_s < TARGET_SECONDS


def test_nfr_08_the_budgets_are_the_ones_the_plan_story_allows():
    assert (BOOKING.budget.max_turns, BOOKING.budget.max_clicks) == (2, 1)
    assert (RESCHEDULE.budget.max_turns, RESCHEDULE.budget.max_clicks) == (2, 1)
    assert (CANCEL.budget.max_turns, CANCEL.budget.max_clicks) == (1, 1)


def test_nfr_08_the_report_has_the_live_format_and_no_message_text(capsys):
    results = run_all()

    report = format_report(results, model="scripted")
    print(report)  # CI shows it with -s; a live run prints the same columns

    lines = report.splitlines()
    assert lines[0] == "NFR-08 report (model=scripted, target < 120s, typing time excluded)"
    assert lines[1].split() == [
        "journey", "turns", "clicks", "elapsed_s", "typing_excl_s", "verdict"
    ]  # fmt: skip
    assert [line.split()[0] for line in lines[2:5]] == ["booking", "reschedule", "cancel"]
    assert lines[-1] == "overall: PASS"
    for text in ("cardiologist", "Move my Tuesday", "cancel it"):
        assert text not in report
    if path := os.environ.get("NFR08_REPORT"):  # lets CI keep the report as a file
        Path(path).write_text(report + "\n")
