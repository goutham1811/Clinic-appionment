"""A backend for the browser tests: the real app and PostgreSQL, a fake model, a fake clock.

Not part of the product. ``uvicorn e2e_server:app_factory --factory --port 8000`` (the Playwright
config starts it). It rebuilds the schema on start, loads one small clinic, scripts the model and
the urgency classifier so no model key is needed, and adds one test-only route that reads the code
the fake SMS provider "sent". Synthetic data only.
"""

import json
import os
from datetime import UTC, datetime, time
from pathlib import Path

from alembic import command
from alembic.config import Config
from assistant.model import ModelReply, ToolUse, say
from assistant.prescreen import ScriptedClassifier
from fastapi import FastAPI
from sqlalchemy import text

from app.clock import FakeClock
from app.config import Settings
from app.db import make_engine
from app.defaults import install_defaults
from app.main import create_app
from app.notifications.sms import FakeSmsProvider
from tests.factories import (
    make_account,
    make_branch,
    make_doctor,
    make_service,
    make_shift,
    make_specialty,
)

BACKEND_DIR = Path(__file__).resolve().parent
START = datetime(2026, 3, 2, 3, 30, tzinfo=UTC)  # Monday 09:00 in the branch timezone


def _tool_results(request) -> list[dict]:
    """The tool results of this turn only (those after the latest typed user message)."""
    found = []
    for message in request.messages[_last_typed(request) + 1 :]:
        if message["role"] == "user" and not isinstance(message["content"], str):
            for block in message["content"]:
                if block.get("type") == "tool_result":
                    body = (
                        block["content"]
                        .removeprefix("<tool_result>")
                        .removesuffix("</tool_result>")
                    )
                    try:
                        found.append(json.loads(body))
                    except ValueError:
                        found.append({})
    return found


def _last_typed(request) -> int:
    for i in range(len(request.messages) - 1, -1, -1):
        message = request.messages[i]
        if message["role"] == "user" and isinstance(message["content"], str):
            return i
    return -1


def _user_text(request) -> str:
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


ENTITIES = {"specialty": "Test Specialty", "profile": "self", "branch": "Test Branch"}


class FakeModel:
    """Books the one time there is when asked to; otherwise answers in one line."""

    def __init__(self, branch_id: int, service_id: int):
        self.branch_id, self.service_id = branch_id, service_id

    def create(self, request) -> ModelReply:
        results = _tool_results(request)
        last = results[-1] if results else {}
        if request.role == "orchestrator":
            if results:
                if "error" in last:
                    return say("Please verify your phone number first.")
                return say(
                    "That time is held for you, but it is not booked yet. "
                    "Check the details and press Confirm to book it."
                )
            said = _user_text(request)
            if "book" in said:
                brief = {"agent": "booking", "intent": "book_appointment", "entities": ENTITIES}
                return _call("delegate", brief, 0)
            if "confirm" in said:
                return say("Please press the Confirm button.")
            return say("Okay.")
        # the Booking Agent: profiles, a time, the hold, the card, then done
        n = len(results)
        if n == 0:
            return _call("list_my_profiles", {}, n)
        if "profiles" in last:
            args = {
                "branch_id": str(self.branch_id),
                "service_id": str(self.service_id),
                "date_from": "2026-03-03",
                "date_to": "2026-03-03",
            }
            return _call("get_availability", args, n)
        if "slots" in last:
            profiles = next(r for r in results if "profiles" in r)["profiles"]
            token = last["slots"][0]["slot_token"]
            args = {"slot_token": token, "profile_id": profiles[0]["profile_id"]}
            return _call("hold_slot", args, n)
        if "hold_id" in last:
            return _call("present_appointment", {"hold_id": last["hold_id"]}, n)
        return _call("submit_result", {"status": "done", "facts": ["The time is held."]}, n)


def app_factory() -> FastAPI:
    settings = Settings(
        environment="test",
        database_url=os.environ.get(
            "E2E_DATABASE_URL", "postgresql+psycopg://clinic:clinic@localhost:5432/clinic_e2e"
        ),
        redis_url=os.environ.get("E2E_REDIS_URL", "redis://localhost:6379/14"),
    )
    engine = make_engine(settings)
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))
    command.upgrade(cfg, "head")
    with engine.begin() as conn:
        install_defaults(conn)
        branch = make_branch(conn)
        specialty = make_specialty(conn)
        service = make_service(conn, specialty, duration_min=30)
        shift = make_shift(conn, "Morning", time(6, 0), time(14, 0))
        make_doctor(
            conn, branch_id=branch, specialty_id=specialty, shift_id=shift, service_ids=[service]
        )
        # returning patients (synthetic numbers) who already have their own profile
        for phone in ("+910000007790", "+910000007791"):
            make_account(conn, phone)
    engine.dispose()

    clock = FakeClock(START)
    sms = FakeSmsProvider(clock)
    app = create_app(
        settings=settings,
        clock=clock,
        sms=sms,
        assistant_model=FakeModel(branch, service),
        assistant_classifier=ScriptedClassifier([lambda t: "chest pain" in t.lower()] * 1000),
    )

    @app.get("/__e2e/last-sms")
    def last_sms(to: str) -> dict:
        sent = sms.last_to(to)
        return {"body": sent.body if sent else None}

    return app
