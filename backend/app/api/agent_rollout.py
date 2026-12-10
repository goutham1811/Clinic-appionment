"""``/admin/agent-rollout``: per-agent canary, rollback, disable and enable (issue #113; plan 13).

Only the narrow ``agent_operator`` role reaches these routes. It has no clinic configuration,
no patient data and no break-glass (docs/admin-access.md). Every change is audited in the same
transaction as the change.
"""

from typing import Annotated, Any

from assistant.rollout import RolloutRefused
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from app.auth.staff_deps import StaffSession, require_roles
from app.rollout_store import UnknownAgent

router = APIRouter(prefix="/admin/agent-rollout", tags=["agent-rollout"])
Operator = Annotated[StaffSession, Depends(require_roles("agent_operator"))]

REFUSAL_STATUS = {
    "unknown_version": 422,
    "invalid_canary": 422,
    "no_canary": 409,
    "nothing_to_roll_back": 409,
}


class Canary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1, max_length=40)
    percent: int = Field(ge=0, le=100)


def _change(request: Request, staff: StaffSession, agent: str, action: str, **kwargs) -> dict:
    try:
        after = request.app.state.rollout_control.change(staff.user_id, agent, action, **kwargs)
    except UnknownAgent:
        raise HTTPException(
            status_code=404, detail={"code": "unknown_agent", "message": "No such agent."}
        ) from None
    except RolloutRefused as refused:
        raise HTTPException(
            status_code=REFUSAL_STATUS.get(refused.code, 422),
            detail={"code": refused.code, "message": "That change cannot be made."},
        ) from None
    return {"agent": agent, "state": after}


@router.get("")
def read_state(request: Request, staff: Operator) -> dict[str, Any]:
    return {"agents": request.app.state.rollout_control.state()}


@router.post("/{agent}/canary")
def start_canary(agent: str, body: Canary, request: Request, staff: Operator) -> dict[str, Any]:
    return _change(request, staff, agent, "canary", version=body.version, percent=body.percent)


@router.post("/{agent}/promote")
def promote(agent: str, request: Request, staff: Operator) -> dict[str, Any]:
    return _change(request, staff, agent, "promote")


@router.post("/{agent}/rollback")
def rollback(agent: str, request: Request, staff: Operator) -> dict[str, Any]:
    return _change(request, staff, agent, "rollback")


@router.post("/{agent}/disable")
def disable(agent: str, request: Request, staff: Operator) -> dict[str, Any]:
    return _change(request, staff, agent, "disable")


@router.post("/{agent}/enable")
def enable(agent: str, request: Request, staff: Operator) -> dict[str, Any]:
    return _change(request, staff, agent, "enable")
