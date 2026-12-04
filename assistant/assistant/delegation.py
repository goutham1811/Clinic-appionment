"""The delegation contract: the brief the orchestrator sends and the result a specialist returns.

Both are validated structures, not free text (plan 4.4). Unknown fields are dropped, so a model
that adds ``patient_name`` to a brief cannot get it to the specialist. Free text is length
capped, and a malformed or oversized result is rejected and becomes an ``error`` result.

Spike subset: no ``task_state_update`` in the result. The server derives task state from what
the executor saw, so the model cannot write it. ``ui`` and ``pending_action`` are likewise
filled in by the server, never taken from the model.
"""

from __future__ import annotations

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


class Entities(BaseModel):
    """What the orchestrator extracted from the latest message. No patient names or phones."""

    model_config = ConfigDict(extra="ignore")

    branch: Short | None = None
    specialty: Short | None = None
    service: Short | None = None
    doctor: Short | None = None
    profile: Short | None = None  # a profile label or relation such as "child"
    date_from: Short | None = None
    date_to: Short | None = None
    time_of_day: Short | None = None
    slot_choice: Short | None = None  # "the second one": resolved against task state


class Brief(BaseModel):
    model_config = ConfigDict(extra="ignore")

    agent: Agent
    intent: Short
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
