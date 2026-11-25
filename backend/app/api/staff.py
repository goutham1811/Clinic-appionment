from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_branch, require_staff
from app.models import Appointment, Doctor, User

router = APIRouter(prefix="/staff", tags=["staff"])


class DoctorOut(BaseModel):
    id: int
    display_name: str
    specialty_id: int
    shift_id: int
    active: bool


class AppointmentOut(BaseModel):
    id: int
    doctor_id: int
    service_id: int
    start_at: dt.datetime
    end_at: dt.datetime
    status: str


@router.get("/branches/{branch_id}/doctors")
def branch_doctors(
    branch_id: int, user: User = Depends(require_staff), db: Session = Depends(get_db)
) -> list[DoctorOut]:
    require_branch(user, branch_id)
    rows = db.scalars(select(Doctor).where(Doctor.branch_id == branch_id).order_by(Doctor.id))
    return [
        DoctorOut(
            id=d.id, display_name=d.display_name, specialty_id=d.specialty_id,
            shift_id=d.shift_id, active=d.active,
        )
        for d in rows
    ]


@router.get("/branches/{branch_id}/appointments")
def branch_appointments(
    branch_id: int, user: User = Depends(require_staff), db: Session = Depends(get_db)
) -> list[AppointmentOut]:
    require_branch(user, branch_id)
    rows = db.scalars(
        select(Appointment).where(Appointment.branch_id == branch_id).order_by(Appointment.start_at)
    )
    return [
        AppointmentOut(
            id=a.id, doctor_id=a.doctor_id, service_id=a.service_id,
            start_at=a.start_at, end_at=a.end_at, status=a.status,
        )
        for a in rows
    ]
