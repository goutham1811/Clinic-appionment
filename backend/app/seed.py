"""Demo clinic data: 2 branches, 3 shifts, 10 specialties, 30 doctors with weekly patterns.

Run with:  python -m app.seed
Staff, admin and privacy officer accounts get random passwords and TOTP secrets, printed once.
Branch details and staffed hours are placeholders until the clinic confirms them (issue #16).
"""

from __future__ import annotations

import datetime as dt
import secrets
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    Branch,
    Doctor,
    DoctorService,
    Policy,
    Retention,
    Service,
    Shift,
    Specialty,
    User,
    WorkingHours,
)
from app.security import hash_password, new_totp_secret

SPECIALTIES = [
    "General Medicine", "Pediatrics", "Dermatology", "Orthopedics", "Cardiology",
    "Gynecology", "ENT", "Ophthalmology", "Dentistry", "Neurology",
]
SHIFTS = [  # name, start, end, crosses midnight
    ("Morning", dt.time(6, 0), dt.time(14, 0), False),
    ("Afternoon", dt.time(14, 0), dt.time(22, 0), False),
    ("Night", dt.time(22, 0), dt.time(6, 0), True),
]
BRANCHES = [
    ("Riverside Branch", "1 Riverside Road (placeholder address)", "+910000000001"),
    ("Lakeview Branch", "2 Lakeview Avenue (placeholder address)", "+910000000002"),
]
FIRST = ["Asha", "Ravi", "Meera", "Arjun", "Divya", "Karthik", "Nisha", "Vikram", "Priya", "Sanjay",
         "Lakshmi", "Rahul", "Anita", "Suresh", "Kavya", "Manoj", "Pooja", "Naveen", "Rekha", "Dinesh"]
LAST = ["Rao", "Nair", "Iyer", "Menon", "Reddy", "Pillai", "Shah", "Das", "Kulkarni", "Bose"]

# Launch defaults from docs/plan.md A10, editable by admin later. To be confirmed in issue #16.
POLICY_DEFAULTS = [
    ("hold_minutes", "Hold duration (minutes)", 5),
    ("staged_request_minutes", "Staged request lifetime (minutes)", 10),
    ("max_pending_actions", "Pending actions per account", 1),
    ("booking_window_days", "Book up to this many days ahead", 60),
    ("min_notice_hours", "Minimum notice for a booking (hours)", 2),
    ("max_reschedules", "Reschedules per appointment", 2),
    ("cancel_until_start", "Cancel or reschedule allowed until the start time", True),
]
RETENTION_DEFAULTS = [  # data class, days (None = until the patient deletes it)
    ("chat_transcripts", 90), ("memory_facts", None), ("appointments", 3 * 365), ("audit_log", 3 * 365),
]
PLACEHOLDER_STAFFED_HOURS = {"start": "08:00", "end": "20:00", "note": "placeholder, see issue #16"}


@dataclass
class Credentials:
    email: str
    password: str
    totp_secret: str


class AlreadySeeded(Exception):
    pass


def _user(db: Session, role: str, name: str, email: str, branch_id: int | None) -> Credentials:
    password, secret = secrets.token_urlsafe(12), new_totp_secret()
    db.add(User(role=role, name=name, email=email, branch_id=branch_id,
                password_hash=hash_password(password), mfa_secret=secret))
    return Credentials(email, password, secret)


def seed_database(db: Session) -> dict[str, Credentials]:
    """Load the demo data into an empty, migrated database. Returns the generated credentials."""
    if db.scalar(select(func.count()).select_from(Branch)):
        raise AlreadySeeded("The database already has branches; refusing to seed twice")

    shifts = [Shift(name=n, start_time=s, end_time=e, crosses_midnight=c) for n, s, e, c in SHIFTS]
    specialties = [Specialty(name=n) for n in SPECIALTIES]
    branches = [
        Branch(name=n, address=a, phone=p, emergency_contact=p, timezone="Asia/Kolkata",
               staffed_hours=PLACEHOLDER_STAFFED_HOURS, active=True)
        for n, a, p in BRANCHES
    ]
    db.add_all(shifts + specialties + branches)
    db.flush()

    # Two services per specialty, shared by both branches.
    services: dict[int, list[Service]] = {}
    for i, spec in enumerate(specialties):
        consult = Service(name=f"{spec.name} consultation", specialty_id=spec.id,
                          appointment_type="consultation", duration_min=30, buffer_min=0,
                          price=Decimal(400 + 100 * i), prep_instructions="Bring previous reports.")
        follow_up = Service(name=f"{spec.name} follow-up", specialty_id=spec.id,
                            appointment_type="follow_up", duration_min=15, buffer_min=0,
                            price=Decimal(250 + 50 * i))
        db.add_all([consult, follow_up])
        services[spec.id] = [consult, follow_up]
    db.flush()

    # 1 or 2 doctors per specialty per branch; two doctors in a specialty work different shifts.
    n = 0
    for b, branch in enumerate(branches):
        for i, spec in enumerate(specialties):
            count = 2 if (i + b) % 2 == 0 else 1
            for k in range(count):
                shift = shifts[(i + b + k) % 3]
                doctor = Doctor(
                    branch_id=branch.id, specialty_id=spec.id, shift_id=shift.id,
                    display_name=f"Dr. {FIRST[n % len(FIRST)]} {LAST[(n // 2) % len(LAST)]}",
                    bio=f"{spec.name} specialist.", active=True,
                )
                db.add(doctor)
                db.flush()
                off_day = n % 7  # one weekly day off, rotating across doctors
                for weekday in range(7):
                    if weekday != off_day:
                        db.add(WorkingHours(doctor_id=doctor.id, weekday=weekday,
                                            start_time=shift.start_time, end_time=shift.end_time))
                consult = services[spec.id][0]
                for svc in services[spec.id]:
                    override = (svc.price * Decimal("1.25")).quantize(Decimal("1")) \
                        if (n % 6 == 0 and svc is consult) else None
                    db.add(DoctorService(doctor_id=doctor.id, service_id=svc.id, price_override=override))
                n += 1

    for key, title, value in POLICY_DEFAULTS:
        db.add(Policy(key=key, title=title, value=value, version=1))
    db.add(Policy(key="cancellation", title="Cancellation policy", version=1,
                  body="Cancellation is free. You can cancel any time before the appointment starts."))
    for data_class, days in RETENTION_DEFAULTS:
        db.add(Retention(data_class=data_class, keep_days=days))

    creds = {
        "admin": _user(db, "admin", "Clinic Admin", "admin@clinic.local", None),
        "privacy_officer": _user(db, "privacy_officer", "Privacy Officer", "privacy@clinic.local", None),
    }
    for b, branch in enumerate(branches, start=1):
        creds[f"staff_branch_{branch.id}"] = _user(
            db, "staff", f"Front Desk {b}", f"frontdesk{b}@clinic.local", branch.id
        )
    db.commit()
    return creds


def main() -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.config import Settings

    engine = create_engine(Settings().database_url)
    with sessionmaker(engine)() as db:
        creds = seed_database(db)
    print("Seeded. Generated logins (shown once, store them safely):")
    for role, c in creds.items():
        print(f"  {role:18} {c.email:26} password={c.password}  totp_secret={c.totp_secret}")


if __name__ == "__main__":
    main()
