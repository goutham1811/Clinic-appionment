"""Read one of the caller's own appointments.

A missing appointment and someone else's give the same answer. The reply shows doctor, date and
time only: no patient name and no health details (plan section 12).
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import Connection, text

from app.api.deps import db_conn
from app.auth.deps import PatientSession, require_patient
from app.auth.sessions import utc_iso
from app.availability import _label as full_date_label
from app.timeutil import to_branch_time

router = APIRouter(tags=["appointments"])


@router.get("/appointments/{appointment_id}")
def get_appointment(
    appointment_id: int,
    patient: Annotated[PatientSession, Depends(require_patient)],
    conn: Annotated[Connection, Depends(db_conn)],
) -> dict:
    row = conn.execute(
        text(
            "SELECT a.id, a.status, a.start_at, a.end_at, a.branch_id, a.profile_id, "
            "d.display_name AS doctor_name, b.timezone "
            "FROM appointments a JOIN doctors d ON d.id = a.doctor_id "
            "JOIN branches b ON b.id = a.branch_id "
            "WHERE a.id = :id AND a.account_id = :account"
        ),
        {"id": appointment_id, "account": patient.account_id},
    ).one_or_none()
    if row is None:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": "No such appointment."}
        )
    return {
        "id": row.id,
        "status": row.status,
        "profile_id": row.profile_id,
        "branch_id": row.branch_id,
        "doctor_name": row.doctor_name,
        "start_at": utc_iso(row.start_at),
        "end_at": utc_iso(row.end_at),
        "label": full_date_label(to_branch_time(row.start_at, row.timezone)),
    }
