"""Privacy-officer routes: break-glass access to patient-level records (D34).

Every route here is for the privacy officer only. Admins, front desk, patients and visitors are
refused by the role check before anything is read. A reason is required and is audited.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.staff_auth import BreakGlassBody
from app.auth.staff_deps import StaffSession, require_roles
from app.patient_records import ProfileNotFound, read_patient_record

router = APIRouter(prefix="/privacy", tags=["privacy"])

PrivacyOfficer = Annotated[StaffSession, Depends(require_roles("privacy_officer"))]


@router.post("/break-glass/profiles/{profile_id}")
def open_patient_record(
    profile_id: int, body: BreakGlassBody, officer: PrivacyOfficer, request: Request
) -> dict:
    state = request.app.state
    try:
        return read_patient_record(
            state.engine, officer, profile_id, body.reason, state.clock.now()
        )
    except ProfileNotFound:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": "No such patient profile."}
        ) from None
