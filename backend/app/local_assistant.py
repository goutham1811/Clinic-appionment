"""LOCAL SCRIPTED ASSISTANT: a fixed script standing in for the model on a developer machine.

Not a product feature. ``ASSISTANT_MODE=local-scripted`` (and only with ``ENVIRONMENT=local``, see
``Settings``) lets the patient chat answer on a normal start without a model key. It does not
understand language: it books the first open time for "book", answers everything else with one
labelled line, and the urgent pre-screen still runs first, with a keyword classifier here instead
of the real model. Every reply starts with ``LABEL`` so nobody mistakes it for the real assistant.
Real model evals run separately (docs/agents.md); this proves nothing about them.
"""

import json
from datetime import timedelta
from typing import Any

from assistant.model import ModelReply, ToolUse, say
from assistant.prescreen.keywords import keyword_hit
from sqlalchemy import Engine, text

from app.clock import Clock

MODE = "local-scripted"
LABEL = "Local scripted mode"
SEARCH_DAYS = 7


def _tool_results(request: Any) -> list[dict]:
    """The tool results of this turn only (those after the latest typed user message)."""
    found: list[dict] = []
    for message in request.messages[_last_typed(request) + 1 :]:
        if message["role"] == "user" and not isinstance(message["content"], str):
            for block in message["content"]:
                if block.get("type") == "tool_result":
                    raw = block["content"]
                    body = raw[raw.find("{") : raw.rfind("}") + 1]
                    try:
                        found.append(json.loads(body))
                    except ValueError:
                        found.append({})
    return found


def _last_typed(request: Any) -> int:
    for i in range(len(request.messages) - 1, -1, -1):
        message = request.messages[i]
        if message["role"] == "user" and isinstance(message["content"], str):
            return i
    return -1


def _user_text(request: Any) -> str:
    context = request.messages[_last_typed(request)]["content"]
    start = context.index("<patient_message>") + len("<patient_message>")
    return context[start : context.index("</patient_message>")].lower()


def _call(name: str, args: dict, n: int) -> ModelReply:
    use = ToolUse(id=f"call-{name}-{n}", name=name, input=args)
    return ModelReply(
        text="",
        tool_uses=[use],
        raw_content=[{"type": "tool_use", "id": use.id, "name": use.name, "input": use.input}],
    )


class LocalKeywordClassifier:
    """Urgent when the pre-screen's own keyword list matches. No model, so no key."""

    def is_urgent(self, text: str) -> bool:
        return keyword_hit(text) is not None


class LocalScriptedModel:
    """Books the first open time for a signed-in patient who says "book"; otherwise one line."""

    def __init__(self, engine: Engine, clock: Clock):
        self._engine, self._clock = engine, clock

    def _target(self) -> tuple[dict, dict] | None:
        """The first doctor's branch and service, and the entities naming them."""
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT d.branch_id, s.id AS service_id, b.name AS branch, "
                    "sp.name AS specialty "
                    "FROM doctors d JOIN doctor_services ds ON ds.doctor_id = d.id "
                    "JOIN services s ON s.id = ds.service_id "
                    "JOIN branches b ON b.id = d.branch_id "
                    "JOIN specialties sp ON sp.id = d.specialty_id ORDER BY d.id LIMIT 1"
                )
            ).first()
        if row is None:
            return None
        ids = {"branch_id": str(row.branch_id), "service_id": str(row.service_id)}
        return ids, {"specialty": row.specialty, "profile": "self", "branch": row.branch}

    def create(self, request: Any) -> ModelReply:
        results = _tool_results(request)
        last = results[-1] if results else {}
        if request.role == "orchestrator":
            return self._orchestrator(request, results, last)
        return self._booking(results, last)

    def _orchestrator(self, request: Any, results: list[dict], last: dict) -> ModelReply:
        if results:
            if "error" in last:
                return say(f"{LABEL}: please verify your phone number first.")
            if last.get("pending_action") or last.get("ui_shown"):
                return say(
                    f"{LABEL}: that time is held for you, but it is not booked yet. "
                    "Check the details and press Confirm to book it."
                )
            return say(f"{LABEL}: no open time was found in the next {SEARCH_DAYS} days.")
        said = _user_text(request)
        if "book" in said:
            target = self._target()
            if target is None:
                return say(f"{LABEL}: there is no clinic data. Run `python -m seed.load` first.")
            brief = {"agent": "booking", "intent": "book_appointment", "entities": target[1]}
            return _call("delegate", brief, 0)
        return say(
            f"{LABEL}: no AI model is connected, so I only follow a fixed script. "
            'Sign in and say "book an appointment" to try a booking, or call the clinic.'
        )

    def _booking(self, results: list[dict], last: dict) -> ModelReply:
        n = len(results)
        if n == 0:
            return _call("list_my_profiles", {}, n)
        if "profiles" in last:
            target = self._target()
            if target is None or not last["profiles"]:
                return _call("submit_result", {"status": "done", "facts": ["Nothing to book."]}, n)
            today = self._clock.now().date()
            args = {
                **target[0],
                "date_from": (today + timedelta(days=1)).isoformat(),
                "date_to": (today + timedelta(days=SEARCH_DAYS)).isoformat(),
            }
            return _call("get_availability", args, n)
        if "slots" in last:
            if not last["slots"]:
                return _call("submit_result", {"status": "done", "facts": ["No open time."]}, n)
            profiles = next(r for r in results if "profiles" in r)["profiles"]
            args = {
                "slot_token": last["slots"][0]["slot_token"],
                "profile_id": profiles[0]["profile_id"],
            }
            return _call("hold_slot", args, n)
        if "hold_id" in last:
            return _call("present_appointment", {"hold_id": last["hold_id"]}, n)
        return _call("submit_result", {"status": "done", "facts": ["The time is held."]}, n)
