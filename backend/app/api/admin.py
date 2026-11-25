from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_admin
from app.models import Branch, User

router = APIRouter(prefix="/admin", tags=["admin"])


class BranchOut(BaseModel):
    id: int
    name: str
    address: str
    phone: str
    emergency_contact: str
    timezone: str
    staffed_hours: dict | None
    active: bool


@router.get("/branches")
def list_branches(_: User = Depends(require_admin), db: Session = Depends(get_db)) -> list[BranchOut]:
    """Configuration data across all branches. Admins get no patient-level data."""
    rows = db.scalars(select(Branch).order_by(Branch.id))
    return [
        BranchOut(
            id=b.id, name=b.name, address=b.address, phone=b.phone,
            emergency_contact=b.emergency_contact, timezone=b.timezone,
            staffed_hours=b.staffed_hours, active=b.active,
        )
        for b in rows
    ]
