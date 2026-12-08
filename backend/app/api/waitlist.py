"""Join the waitlist over HTTP (plan sections 7 and 8.3).

The account comes from the verified session; the client names one of its own profiles, a branch,
a service and a time window, never a patient. Offers are sent by the backend when a matching
time frees up, not from here.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import AfterValidator, BaseModel, ConfigDict

from app import profiles, waitlist
from app.api.bookings import Patient, _refuse
from app.auth.sessions import utc_iso

router = APIRouter(tags=["waitlist"])


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("the time needs a timezone")
    return value


Aware = Annotated[datetime, AfterValidator(_aware)]


class JoinIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_id: int
    branch_id: int
    service_id: int
    doctor_id: int | None = None
    window_start: Aware
    window_end: Aware


class WaitlistOut(BaseModel):
    id: int
    status: str
    profile_id: int
    profile_label: str  # "Profile 1 (child)"; names are never returned
    branch_id: int
    service_id: int
    doctor_id: int | None
    window_start: str
    window_end: str


@router.post("/waitlist", status_code=201, response_model=WaitlistOut)
def join_waitlist(body: JoinIn, request: Request, patient: Patient) -> WaitlistOut:
    state = request.app.state
    try:
        entry = waitlist.join_waitlist(
            state.engine,
            account_id=patient.account_id,
            profile_id=body.profile_id,
            branch_id=body.branch_id,
            service_id=body.service_id,
            doctor_id=body.doctor_id,
            window_start=body.window_start,
            window_end=body.window_end,
            now=state.clock.now(),
        )
    except profiles.ProfileNotFound:
        _refuse(404, "not_found", "No such profile.")
    except profiles.GuardianConsentRequired:
        _refuse(
            409,
            "guardian_consent_required",
            "A guardian's consent must be recorded before this profile can join the waitlist.",
        )
    except waitlist.ServiceNotFound:
        _refuse(404, "not_found", "That service is not available at that branch or doctor.")
    except waitlist.InvalidWindow:
        _refuse(
            422,
            "invalid_window",
            "The waiting window must end in the future and be at least as long as the visit.",
        )
    return WaitlistOut(
        id=entry.id,
        status=entry.status,
        profile_id=entry.profile_id,
        profile_label=entry.profile_label,
        branch_id=entry.branch_id,
        service_id=entry.service_id,
        doctor_id=entry.doctor_id,
        window_start=utc_iso(entry.window_start),
        window_end=utc_iso(entry.window_end),
    )
