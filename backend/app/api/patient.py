from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import PatientContext, get_db, require_patient
from app.models import PatientProfile

router = APIRouter(prefix="/patient", tags=["patient"])


class ProfileOut(BaseModel):
    id: int
    name: str
    relationship: str
    is_minor: bool
    date_of_birth: dt.date | None


def _out(p: PatientProfile) -> ProfileOut:
    return ProfileOut(
        id=p.id,
        name=p.name,
        relationship=p.relationship,
        is_minor=p.is_minor,
        date_of_birth=p.date_of_birth,
    )


@router.get("/profiles")
def list_profiles(
    ctx: PatientContext = Depends(require_patient), db: Session = Depends(get_db)
) -> list[ProfileOut]:
    rows = db.scalars(
        select(PatientProfile).where(PatientProfile.account_id == ctx.account.id).order_by(PatientProfile.id)
    )
    return [_out(p) for p in rows]


@router.get("/profiles/{profile_id}")
def get_profile(
    profile_id: int, ctx: PatientContext = Depends(require_patient), db: Session = Depends(get_db)
) -> ProfileOut:
    profile = db.get(PatientProfile, profile_id)
    # Someone else's profile looks exactly like one that does not exist.
    if profile is None or profile.account_id != ctx.account.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Profile not found")
    return _out(profile)
