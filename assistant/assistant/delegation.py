"""The delegation contract: the brief the orchestrator sends and the result a specialist returns.

Both are validated structures, not free text (plan 4.4). Unknown fields are dropped, so a model
that adds ``patient_name`` to a brief cannot get it to the specialist. Free text is length
capped, and a malformed or oversized result is rejected and becomes an ``error`` result.

Spike subset: no ``task_state_update`` in the result. The server derives task state from what
the executor saw, so the model cannot write it. ``ui`` and ``pending_action`` are likewise
filled in by the server, never taken from the model.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)

Agent = Literal["booking", "reschedule", "cancellation", "faq"]


def _capped(limit: int):
    """Free text over its limit is cut to the limit (plan 8.5 gate 15); a non-string still fails."""

    def cap(value: Any) -> Any:
        return value[:limit] if isinstance(value, str) else value

    return BeforeValidator(cap)


Short = Annotated[str, _capped(80), StringConstraints(max_length=80)]
Sentence = Annotated[str, _capped(240), StringConstraints(max_length=240)]


_INTENT = re.compile(r"[a-z][a-z_]{0,39}")
_ENTITY = re.compile(r"[A-Za-z0-9 .,'_:()/-]{1,40}")


def _label(value: Any) -> Any:
    """An intent is a short snake_case label. A sentence is not a label and is replaced, so a
    patient's words cannot ride in it (plan 12: briefs carry no health details)."""
    if isinstance(value, str):
        return value if _INTENT.fullmatch(value) else "unspecified"
    return value


def _entity_value(value: Any) -> Any:
    """An entity is a short value (a label, an ID, a date). Free text is dropped."""
    if isinstance(value, str):
        value = value.strip()
        return value if _ENTITY.fullmatch(value) else None
    return value


Label = Annotated[str, BeforeValidator(_label)]
Entity = Annotated[str | None, BeforeValidator(_entity_value)]


class Entities(BaseModel):
    """What the orchestrator extracted from the latest message. No patient names or phones."""

    model_config = ConfigDict(extra="ignore")

    branch: Entity = None
    specialty: Entity = None
    service: Entity = None
    doctor: Entity = None
    profile: Entity = None  # a profile label or relation such as "child"
    date_from: Entity = None
    date_to: Entity = None
    time_of_day: Entity = None
    slot_choice: Entity = None  # "the second one": resolved against task state


class Brief(BaseModel):
    model_config = ConfigDict(extra="ignore")

    agent: Agent
    intent: Label
    entities: Entities = Field(default_factory=Entities)


class PendingAction(BaseModel):
    type: Literal["booking", "reschedule", "cancellation"]
    id: str


class HandoffRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    reason_code: Short
    summary: Sentence


class SubmittedResult(BaseModel):
    """What a specialist may say about its own work (the ``submit_result`` tool input)."""

    model_config = ConfigDict(extra="ignore")

    status: Literal["done", "needs_input", "handoff_needed", "error"]
    facts: Annotated[list[Sentence], Field(max_length=8)] = Field(default_factory=list)
    question: Sentence | None = None
    handoff: HandoffRequest | None = None


class AgentResult(BaseModel):
    """The validated result the orchestrator receives."""

    status: Literal["done", "needs_input", "handoff_needed", "error"]
    facts: list[str] = Field(default_factory=list)
    question: str | None = None
    handoff: HandoffRequest | None = None
    pending_action: PendingAction | None = None
    ui: list[dict] = Field(default_factory=list)


def error_result(reason: str) -> AgentResult:
    return AgentResult(status="error", facts=[reason])


def parse_submitted(raw: object) -> SubmittedResult | None:
    try:
        return SubmittedResult.model_validate(raw)
    except ValidationError:
        return None


def fence(label: str, text: str) -> str:
    """Wrap third-party text as data. Angle brackets inside are neutralised, so the text
    cannot close the fence or open a fake one."""
    safe = text.replace("<", "‹").replace(">", "›")
    return f"<{label}>{safe}</{label}>"
