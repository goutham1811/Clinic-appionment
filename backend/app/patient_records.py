"""Patient-level record access for the privacy officer's break-glass (plan sections 9.8, 12, D34).

Admins have configuration and aggregates only. This is the one place patient-level data leaves
the database for a person who is not the patient, and only for the named privacy officer. Every
call needs a reason and writes the reason and the access to the audit log in the same
transaction as the read, so there is no read without an audit entry.

The audit entry names what was opened (the profile id) and the reason. It never holds the
patient's name, phone number or any health detail.
"""

from datetime import datetime

from sqlalchemy import Engine, text

from app.audit import write_audit
from app.auth.staff_sessions import StaffSession
from app.profiles import is_minor
from app.timeutil import to_branch_time


class ProfileNotFound(Exception):
    pass


def read_patient_record(
    engine: Engine, officer: StaffSession, profile_id: int, reason: str, now: datetime
) -> dict:
    """Return one profile, its account contact details and its appointments, audited.

    Raises ``ProfileNotFound`` for an unknown profile; the attempt is audited either way.
    """
    with engine.begin() as conn:
        profile = conn.execute(
            text(
                "SELECT p.id, p.account_id, p.name, p.relationship, p.date_of_birth, p.is_minor, "
                "p.guardian_consent_at, p.preferred_branch_id, a.phone, a.verified "
                "FROM patient_profiles p JOIN patient_accounts a ON a.id = p.account_id "
                "WHERE p.id = :id"
            ),
            {"id": profile_id},
        ).one_or_none()
        appointments = (
            conn.execute(
                text(
                    "SELECT ap.id, ap.status, ap.created_via, ap.branch_id, ap.doctor_id, "
                    "ap.service_id, ap.start_at, ap.end_at, b.timezone "
                    "FROM appointments ap JOIN branches b ON b.id = ap.branch_id "
                    "WHERE ap.profile_id = :id ORDER BY ap.start_at"
                ),
                {"id": profile_id},
            ).all()
            if profile is not None
            else []
        )
        write_audit(
            conn,
            actor=f"user:{officer.user_id}",
            action="privacy.break_glass_access",
            entity="patient_profile",
            entity_id=profile_id,
            at=now,
            after={
                "reason": reason,
                "found": profile is not None,
                "resources": ["profile", "account", "appointments"],
                "appointment_count": len(appointments),
            },
        )
    if profile is None:
        raise ProfileNotFound
    return {
        "profile": {
            "id": profile.id,
            "account_id": profile.account_id,
            "name": profile.name,
            "relationship": profile.relationship,
            "date_of_birth": None
            if profile.date_of_birth is None
            else profile.date_of_birth.isoformat(),
            # Derived from the date of birth at read time (D15), as GET /profiles does; the
            # stored column only covers a profile with no date of birth.
            "is_minor": (
                is_minor(profile.date_of_birth, now) if profile.date_of_birth else profile.is_minor
            ),
            "guardian_consent_at": (
                None
                if profile.guardian_consent_at is None
                else profile.guardian_consent_at.isoformat()
            ),
            "preferred_branch_id": profile.preferred_branch_id,
        },
        "account": {"id": profile.account_id, "phone": profile.phone, "verified": profile.verified},
        "appointments": [
            {
                "id": row.id,
                "status": row.status,
                "created_via": row.created_via,
                "branch_id": row.branch_id,
                "doctor_id": row.doctor_id,
                "service_id": row.service_id,
                # Branch time with the full date: the overnight shift crosses midnight.
                "start_at": to_branch_time(row.start_at, row.timezone).isoformat(),
                "end_at": to_branch_time(row.end_at, row.timezone).isoformat(),
            }
            for row in appointments
        ],
    }
