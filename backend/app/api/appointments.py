"""Read the caller's own appointments: all of them, or one.

Both routes are scoped by the session's account. A missing appointment and someone else's give the
same answer. The replies show the visit only (doctor, service, branch, date and time): no patient
name and no health details (plan section 12).
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import Connection, text

from app.api.deps import db_conn
from app.auth.deps import PatientSession, require_patient
from app.auth.sessions import utc_iso
from app.auth.staff_deps import require_staff_session
from app.availability import _label as full_date_label
from app.changes import is_changeable
from app.timeutil import to_branch_time

router = APIRouter(tags=["appointments"])


def _patient_only(request: Request) -> PatientSession:
    """The patient session. A signed-in portal user gets 403, not a request to verify a phone."""
    try:
        return require_patient(request)
    except HTTPException as refused:
        try:
            require_staff_session(request)
        except HTTPException:
            raise refused from None
        raise HTTPException(
            status_code=403,
            detail={"code": "forbidden", "message": "Your role cannot do this."},
        ) from None


@router.get("/appointments")
def list_appointments(
    request: Request,
    patient: Annotated[PatientSession, Depends(_patient_only)],
    conn: Annotated[Connection, Depends(db_conn)],
) -> dict:
    now = request.app.state.clock.now()
    rows = conn.execute(
        text(
            "SELECT a.id, a.status, a.start_at, a.end_at, a.branch_id, b.name AS branch_name, "
            "b.timezone, d.display_name AS doctor_name, a.service_id, s.name AS service_name "
            "FROM appointments a JOIN doctors d ON d.id = a.doctor_id "
            "JOIN branches b ON b.id = a.branch_id "
            "JOIN services s ON s.id = a.service_id "
            "WHERE a.account_id = :account ORDER BY a.start_at, a.id"
        ),
        {"account": patient.account_id},
    )
    appointments = []
    for row in rows:
        local = to_branch_time(row.start_at, row.timezone)
        appointments.append(
            {
                "id": row.id,
                "status": row.status,
                "can_change": is_changeable(row, now),
                "branch_id": row.branch_id,
                "branch_name": row.branch_name,
                "doctor_name": row.doctor_name,
                "service_id": row.service_id,
                "service_name": row.service_name,
                "start_at": utc_iso(row.start_at),
                "end_at": utc_iso(row.end_at),
                "date": local.date().isoformat(),
                "time": f"{local:%H:%M}",
                "label": full_date_label(local),
            }
        )
    return {"appointments": appointments}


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
