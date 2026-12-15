"""The scripted NFR-08 run: simulated patients on the scripted model and the stub backend.

Not a test file (no ``test_`` prefix): ``test_nfr08.py`` imports it, and so does the command
``python -m tests.nfr08_scripted`` (run from ``assistant/``), which prints the report a live run
would print. Nothing calls a real model or SMS service; no key is read.
"""

from __future__ import annotations

from assistant.buttons import press_confirm, press_confirm_request
from assistant.model import ScriptedModel
from assistant.nfr08 import (
    Budget,
    Confirm,
    ConfirmOutcome,
    Journey,
    JourneyResult,
    Say,
    TurnOutcome,
    format_report,
    run_journey,
)
from assistant.runtime import run_turn

from .helpers import make_world
from .test_booking_flows import hold_first_offered, show_times
from .test_reschedule_cancel import cancel_script, show_new_times, stage_reschedule

# Typed messages and button presses each journey may take. Slot cards are read, not clicked:
# the patient says "the first one". Confirm is the only click.
BOOKING = Journey(
    "booking",
    (
        Say("a cardiologist Saturday for my child"),
        Say("the first one"),
        Confirm(),
    ),
    Budget(max_turns=2, max_clicks=1),
)
RESCHEDULE = Journey(
    "reschedule",
    (
        Say("Move my Tuesday slot"),
        Say("the first one"),
        Confirm(),
    ),
    Budget(max_turns=2, max_clicks=1),
)
CANCEL = Journey(
    "cancel",
    (
        Say("cancel it"),
        Confirm(),
    ),
    Budget(max_turns=1, max_clicks=1),
)
JOURNEYS = (BOOKING, RESCHEDULE, CANCEL)


class ScriptedDriver:
    """Plays one journey against the real turn runtime with a scripted model."""

    def __init__(self, name: str):
        self._clock, self.backend, self.session = make_world()
        self._name = name
        self._turn = 0

    def _model(self) -> ScriptedModel:
        """The scripted model for this patient's next typed message."""
        s = self.session
        models = {
            "booking": [lambda: show_times(s), lambda: hold_first_offered(s)],
            "reschedule": [
                lambda: ScriptedModel(show_new_times()),
                lambda: ScriptedModel(stage_reschedule(s)),
            ],
            "cancel": [lambda: ScriptedModel(cancel_script())],
        }
        model = models[self._name][self._turn]()
        self._turn += 1
        return model

    def send(self, message: str) -> TurnOutcome:
        result = run_turn(
            model=self._model(), backend=self.backend, session=self.session, message=message
        )
        pending = result.pending_action
        return TurnOutcome(result.reply, pending["id"] if pending else None)

    def confirm(self, pending_id: str) -> ConfirmOutcome:
        press = press_confirm if self._name == "booking" else press_confirm_request
        outcome = press(self.backend, self.session, pending_id)
        return ConfirmOutcome(outcome.status == "confirmed", outcome.message)


def run_all() -> list[JourneyResult]:
    return [run_journey(journey, ScriptedDriver(journey.name)) for journey in JOURNEYS]


if __name__ == "__main__":
    results = run_all()
    print(format_report(results, model="scripted"))
    raise SystemExit(0 if all(r.passed for r in results) else 1)
