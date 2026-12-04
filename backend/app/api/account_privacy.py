"""Patient privacy routes: the memory view and deletion requests (plan 8.7 and 12)."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import Connection

from app.api.deps import db_conn
from app.auth.deps import PatientSession, require_patient
from app.auth.sessions import utc_iso
from app.privacy import (
    DONE_MESSAGE,
    KEPT_MESSAGE,
    MemoryFactNotFound,
    delete_all_memory,
    delete_memory_fact,
    list_memory,
    request_deletion,
)

router = APIRouter(tags=["privacy"])

Patient = Annotated[PatientSession, Depends(require_patient)]


@router.get("/account/memory")
def my_memory(patient: Patient, conn: Annotated[Connection, Depends(db_conn)]) -> dict:
    facts = list_memory(conn, patient.account_id)
    return {"facts": [{**f, "created_at": utc_iso(f["created_at"])} for f in facts]}


@router.delete("/account/memory/{fact_id}")
def forget_one(fact_id: int, patient: Patient, request: Request) -> dict:
    try:
        delete_memory_fact(request.app.state.engine, patient.account_id, fact_id)
    except MemoryFactNotFound:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": "No such memory."}
        ) from None
    return {"deleted": 1}


@router.delete("/account/memory")
def forget_all(patient: Patient, request: Request) -> dict:
    return {"deleted": delete_all_memory(request.app.state.engine, patient.account_id)}


@router.post("/account/deletion-request")
def ask_for_deletion(patient: Patient, request: Request) -> dict:
    """Delete the patient's chats and memory at once and anonymise the account (D35)."""
    state = request.app.state
    kept = request_deletion(state.engine, patient.account_id, state.clock.now())
    return {
        "status": "deleted",
        "upcoming_appointments_kept": kept,
        "message": KEPT_MESSAGE if kept else DONE_MESSAGE,
    }
