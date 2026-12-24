"""Admin configuration: branches, shifts, doctors, services, prices, policies, retention periods
and accounts (plan sections 6, 9.8 and 12).

Every function takes the caller's open transaction, so a change and its audit entry commit
together or not at all. Nothing here reads patient data: the admin role is a configuration
role. Business rules stay in this backend:

- A new branch starts inactive. The catalog and availability only read active branches, so it
  is not offered until an admin activates it, and once they do it is offered with no deploy.
- A price or a policy is versioned: ``price_versions`` and ``policy_versions`` keep what each
  version said, and the audit log keeps who changed what, before and after.
- Policy values are typed. Only the keys the backend reads can carry a value, and each value
  must fit its key. A policy with only text (a ``body``) can be added freely.
- A branch or doctor with upcoming confirmed appointments is not switched off from here (D9).
- A shift that doctors work cannot be edited here: their working hours come from it. Moving a
  doctor to another shift regenerates their hours and is refused while confirmed appointments
  would be stranded (D9), by the same rule the staff portal applies.
- A doctor changes specialty only once they have no upcoming confirmed appointments for, and no
  longer offer, services of the old one, so they never silently offer a service outside it.
- A retention period is changed only for a class the retention job deletes by age. The change
  deletes nothing itself: the next run follows the new value (PRV-04). Handoff text is deleted
  with its ticket, so it is never given a longer period than the ticket metadata.
- An admin never changes their own role or turns their own account off, and the last active admin
  is never removed. Turning an account off ends all its sessions. An admin who was removed while
  their own request waited changes no account.
"""

import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal
from typing import Any

from sqlalchemy import Connection, text

from app.audit import write_audit
from app.auth.staff import CreatedStaffUser, create_staff_user
from app.catalog import money
from app.config import Settings
from app.jobs import retention
from app.staff_schedule import Conflicts, NotFound, move_to_shift, put_on_shift, shift_times

MAX_POLICY_INT = 10_000
POLICY_KEY = re.compile(r"^[a-z][a-z0-9_]{1,63}$")

# The policies the backend reads, with the kind of value each takes and its smallest allowed
# value. A key not listed here carries text only.
POLICY_RULES: dict[str, tuple[str, int]] = {
    "hold_minutes": ("int", 1),
    "max_active_holds": ("int", 1),
    "booking_window_days": ("int", 1),
    "min_notice_hours": ("int", 0),
    "max_reschedules": ("int", 0),
    "staged_request_minutes": ("int", 1),
    "slot_token_minutes": ("int", 1),
}


@dataclass
class AdminError(Exception):
    """A refused change. ``status`` is the HTTP status the API answers with."""

    status: int
    code: str
    message: str
    extra: dict[str, Any] = field(default_factory=dict)


MAX_SERVICE_MINUTES = 1440  # a service's duration plus buffer must fit in one day


def _inactive_service(service_id: int) -> AdminError:
    return AdminError(409, "service_inactive", f"Service {service_id} is not active.")


def _check_service_length(duration_min: int, buffer_min: int) -> None:
    if duration_min + buffer_min > MAX_SERVICE_MINUTES:
        raise AdminError(
            422,
            "invalid_service",
            f"Duration and buffer together cannot exceed {MAX_SERVICE_MINUTES} minutes.",
        )


def _not_found(what: str, key: object) -> AdminError:
    return AdminError(404, "not_found", f"No such {what}: {key}.")


def _audit(conn: Connection, actor: int, now: datetime, action: str, entity: str, entity_id, **kw):
    write_audit(
        conn,
        actor=f"user:{actor}",
        action=f"admin.{action}",
        entity=entity,
        entity_id=entity_id,
        at=now,
        before=kw.get("before"),
        after=kw.get("after"),
    )


def _hhmm(value: time) -> str:
    return value.strftime("%H:%M")


# ---- branches ----

BRANCH_FIELDS = ("name", "address", "phone", "emergency_contact", "timezone", "staffed_hours")


def _branch(conn: Connection, branch_id: int, *, lock: bool = False) -> dict[str, Any]:
    row = (
        conn.execute(
            text(
                "SELECT id, name, address, phone, emergency_contact, timezone, staffed_hours, "
                f"active FROM branches WHERE id = :id{' FOR UPDATE' if lock else ''}"
            ),
            {"id": branch_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise _not_found("branch", branch_id)
    return dict(row)


def list_branches(conn: Connection) -> list[dict[str, Any]]:
    ids = conn.execute(text("SELECT id FROM branches ORDER BY name, id")).scalars().all()
    return [_branch(conn, branch_id) for branch_id in ids]


def create_branch(conn: Connection, actor: int, now: datetime, data: dict[str, Any]) -> dict:
    """Add a branch. It starts inactive so staff, doctors and shifts can be set up first."""
    values = {**data, "staffed_hours": data.get("staffed_hours") or {}}
    branch_id = conn.execute(
        text(
            "INSERT INTO branches (name, address, phone, emergency_contact, timezone, "
            "staffed_hours, active) VALUES (:name, :address, :phone, :emergency_contact, "
            ":timezone, CAST(:hours AS jsonb), false) RETURNING id"
        ),
        {**values, "hours": json.dumps(values["staffed_hours"])},
    ).scalar_one()
    branch = _branch(conn, branch_id)
    _audit(conn, actor, now, "branch.create", "branch", branch_id, after=branch)
    return branch


def update_branch(
    conn: Connection, actor: int, now: datetime, branch_id: int, changes: dict[str, Any]
) -> dict:
    current = _branch(conn, branch_id, lock=True)
    changed = {k: v for k, v in changes.items() if k in BRANCH_FIELDS and v != current[k]}
    if not changed:
        return current
    assignments = ", ".join(
        f"{name} = CAST(:{name} AS jsonb)" if name == "staffed_hours" else f"{name} = :{name}"
        for name in changed
    )
    params = {k: json.dumps(v) if k == "staffed_hours" else v for k, v in changed.items()}
    conn.execute(
        text(f"UPDATE branches SET {assignments} WHERE id = :id"), {**params, "id": branch_id}
    )
    _audit(
        conn,
        actor,
        now,
        "branch.update",
        "branch",
        branch_id,
        before={k: current[k] for k in changed},
        after=changed,
    )
    return _branch(conn, branch_id)


def activate_branch(conn: Connection, actor: int, now: datetime, branch_id: int) -> dict:
    """Make a branch live in the assistant. It needs staffed hours and at least one doctor."""
    current = _branch(conn, branch_id, lock=True)
    if current["active"]:
        return current
    missing = []
    if not current["staffed_hours"]:
        missing.append("staffed_hours")
    has_doctor = conn.execute(
        text("SELECT EXISTS (SELECT 1 FROM doctors WHERE branch_id = :b AND active)"),
        {"b": branch_id},
    ).scalar_one()
    if not has_doctor:
        missing.append("doctor")
    if missing:
        raise AdminError(
            422,
            "branch_not_ready",
            "Add " + " and ".join(m.replace("_", " ") for m in missing) + " before activating.",
            {"missing": missing},
        )
    conn.execute(text("UPDATE branches SET active = true WHERE id = :id"), {"id": branch_id})
    _audit(
        conn,
        actor,
        now,
        "branch.activate",
        "branch",
        branch_id,
        before={"active": False},
        after={"active": True},
    )
    return _branch(conn, branch_id)


def _upcoming(conn: Connection, now: datetime, column: str, entity_id: int) -> int:
    return conn.execute(
        text(
            f"SELECT count(*) FROM appointments WHERE {column} = :id "
            "AND status = 'confirmed' AND end_at > :now"
        ),
        {"id": entity_id, "now": now},
    ).scalar_one()


def deactivate_branch(conn: Connection, actor: int, now: datetime, branch_id: int) -> dict:
    current = _branch(conn, branch_id, lock=True)
    if not current["active"]:
        return current
    count = _upcoming(conn, now, "branch_id", branch_id)
    if count:
        raise AdminError(
            409,
            "has_upcoming_appointments",
            "Move or cancel the upcoming appointments at this branch first.",
            {"upcoming_appointments": count},
        )
    conn.execute(text("UPDATE branches SET active = false WHERE id = :id"), {"id": branch_id})
    _audit(
        conn,
        actor,
        now,
        "branch.deactivate",
        "branch",
        branch_id,
        before={"active": True},
        after={"active": False},
    )
    return _branch(conn, branch_id)


# ---- shifts ----


def _shift(conn: Connection, shift_id: int, *, lock: bool = False) -> dict[str, Any]:
    row = conn.execute(
        text(
            "SELECT id, name, start_time, end_time, crosses_midnight FROM shifts "
            f"WHERE id = :id{' FOR UPDATE' if lock else ''}"
        ),
        {"id": shift_id},
    ).one_or_none()
    if row is None:
        raise _not_found("shift", shift_id)
    return {
        "id": row.id,
        "name": row.name,
        "start_time": _hhmm(row.start_time),
        "end_time": _hhmm(row.end_time),
        "crosses_midnight": row.crosses_midnight,
    }


def list_shifts(conn: Connection) -> list[dict[str, Any]]:
    ids = conn.execute(text("SELECT id FROM shifts ORDER BY start_time, id")).scalars().all()
    return [_shift(conn, shift_id) for shift_id in ids]


def create_shift(
    conn: Connection, actor: int, now: datetime, name: str, start: time, end: time
) -> dict:
    shift_id = conn.execute(
        text(
            "INSERT INTO shifts (name, start_time, end_time, crosses_midnight) "
            "VALUES (:n, :s, :e, :c) RETURNING id"
        ),
        {"n": name, "s": start, "e": end, "c": end <= start},
    ).scalar_one()
    shift = _shift(conn, shift_id)
    _audit(conn, actor, now, "shift.create", "shift", shift_id, after=shift)
    return shift


def update_shift(
    conn: Connection, actor: int, now: datetime, shift_id: int, changes: dict[str, Any]
) -> dict:
    current = _shift(conn, shift_id, lock=True)
    in_use = conn.execute(
        text("SELECT EXISTS (SELECT 1 FROM doctors WHERE shift_id = :id)"), {"id": shift_id}
    ).scalar_one()
    if in_use:
        raise AdminError(
            409,
            "shift_in_use",
            "Doctors work this shift. Create a new shift, or change the doctors' hours.",
        )
    name = changes.get("name", current["name"])
    start = changes.get("start_time") or time.fromisoformat(current["start_time"])
    end = changes.get("end_time") or time.fromisoformat(current["end_time"])
    if start == end:
        raise AdminError(422, "invalid_shift", "A shift cannot start and end at the same time.")
    conn.execute(
        text(
            "UPDATE shifts SET name = :n, start_time = :s, end_time = :e, crosses_midnight = :c "
            "WHERE id = :id"
        ),
        {"n": name, "s": start, "e": end, "c": end <= start, "id": shift_id},
    )
    shift = _shift(conn, shift_id)
    if shift != current:
        _audit(conn, actor, now, "shift.update", "shift", shift_id, before=current, after=shift)
    return shift


# ---- services and prices ----


def _price_scope(doctor_id: int | None) -> str:
    return "doctor_id IS NULL" if doctor_id is None else "doctor_id = :d"


def _record_price(
    conn: Connection,
    actor: int,
    now: datetime,
    service_id: int,
    doctor_id: int | None,
    old: Decimal | None,
    new: Decimal | None,
) -> None:
    """Append a version to the price history of a service (or of one doctor's override).

    A price that existed before its first admin change becomes version 1 with no author, then
    the change is the next version.
    """
    if old == new:
        return
    params = {"s": service_id, "d": doctor_id}
    top = conn.execute(
        text(
            f"SELECT max(version) FROM price_versions WHERE service_id = :s "
            f"AND {_price_scope(doctor_id)}"
        ),
        params,
    ).scalar_one()
    insert = (
        "INSERT INTO price_versions (service_id, doctor_id, version, price, changed_by, "
        "changed_at) VALUES (:s, :d, :v, :p, :by, :at)"
    )
    if top is None:
        top = 0
        if old is not None:
            conn.execute(text(insert), {**params, "v": 1, "p": old, "by": None, "at": None})
            top = 1
    conn.execute(text(insert), {**params, "v": top + 1, "p": new, "by": actor, "at": now})


def _service(conn: Connection, service_id: int, *, lock: bool = False) -> dict[str, Any]:
    row = conn.execute(
        text(
            "SELECT s.id, s.name, s.specialty_id, s.appointment_type, s.duration_min, "
            "s.buffer_min, s.price, s.prep_instructions, s.active, "
            "COALESCE((SELECT max(version) FROM price_versions v WHERE v.service_id = s.id "
            "AND v.doctor_id IS NULL), 1) AS price_version "
            f"FROM services s WHERE s.id = :id{' FOR UPDATE OF s' if lock else ''}"
        ),
        {"id": service_id},
    ).one_or_none()
    if row is None:
        raise _not_found("service", service_id)
    return {
        "id": row.id,
        "name": row.name,
        "specialty_id": row.specialty_id,
        "appointment_type": row.appointment_type,
        "duration_min": row.duration_min,
        "buffer_min": row.buffer_min,
        "price": money(row.price),
        "price_version": row.price_version,
        "prep_instructions": row.prep_instructions,
        "active": row.active,
    }


def list_services(conn: Connection) -> list[dict[str, Any]]:
    ids = conn.execute(text("SELECT id FROM services ORDER BY name, id")).scalars().all()
    return [_service(conn, service_id) for service_id in ids]


def create_service(conn: Connection, actor: int, now: datetime, data: dict[str, Any]) -> dict:
    _check_service_length(data["duration_min"], data["buffer_min"])
    if not conn.execute(
        text("SELECT 1 FROM specialties WHERE id = :id"), {"id": data["specialty_id"]}
    ).scalar():
        raise _not_found("specialty", data["specialty_id"])
    service_id = conn.execute(
        text(
            "INSERT INTO services (name, specialty_id, appointment_type, duration_min, "
            "buffer_min, price, prep_instructions) VALUES (:name, :specialty_id, "
            ":appointment_type, :duration_min, :buffer_min, :price, :prep_instructions) "
            "RETURNING id"
        ),
        data,
    ).scalar_one()
    _record_price(conn, actor, now, service_id, None, None, data["price"])
    service = _service(conn, service_id)
    _audit(conn, actor, now, "service.create", "service", service_id, after=service)
    return service


SERVICE_FIELDS = ("name", "appointment_type", "duration_min", "buffer_min", "price")


def update_service(
    conn: Connection, actor: int, now: datetime, service_id: int, changes: dict[str, Any]
) -> dict:
    current = _service(conn, service_id, lock=True)
    _check_service_length(
        changes.get("duration_min", current["duration_min"]),
        changes.get("buffer_min", current["buffer_min"]),
    )
    old_price = Decimal(current["price"])
    columns = (*SERVICE_FIELDS, "prep_instructions", "active")
    shown = {k: (money(v) if k == "price" else v) for k, v in changes.items() if k in columns}
    changed = {
        k: v
        for k, v in shown.items()
        if v != current[k]  # a price is compared as its two-decimal string
    }
    if not changed:
        return current
    conn.execute(
        text(
            "UPDATE services SET " + ", ".join(f"{k} = :{k}" for k in changed) + " WHERE id = :id"
        ),
        {**{k: changes[k] for k in changed}, "id": service_id},
    )
    if "price" in changed:
        _record_price(conn, actor, now, service_id, None, old_price, changes["price"])
    _audit(
        conn,
        actor,
        now,
        "service.update",
        "service",
        service_id,
        before={k: current[k] for k in changed},
        after=changed,
    )
    return _service(conn, service_id)


def set_doctor_service(
    conn: Connection,
    actor: int,
    now: datetime,
    doctor_id: int,
    service_id: int,
    price_override: Decimal | None,
) -> dict:
    """Offer a service from a doctor, with or without a price of their own."""
    if not conn.execute(
        text("SELECT 1 FROM doctors WHERE id = :id FOR UPDATE"), {"id": doctor_id}
    ).scalar():
        raise _not_found("doctor", doctor_id)
    if not _service(conn, service_id)["active"]:  # 404 for an unknown service
        raise _inactive_service(service_id)
    row = conn.execute(
        text("SELECT price_override FROM doctor_services WHERE doctor_id = :d AND service_id = :s"),
        {"d": doctor_id, "s": service_id},
    ).one_or_none()
    old = None if row is None else row.price_override
    after = {"price_override": None if price_override is None else money(price_override)}
    if row is not None and old == price_override:
        return {"doctor_id": doctor_id, "service_id": service_id, **after}
    conn.execute(
        text(
            "INSERT INTO doctor_services (doctor_id, service_id, price_override) "
            "VALUES (:d, :s, :p) ON CONFLICT (doctor_id, service_id) "
            "DO UPDATE SET price_override = EXCLUDED.price_override"
        ),
        {"d": doctor_id, "s": service_id, "p": price_override},
    )
    _record_price(conn, actor, now, service_id, doctor_id, old, price_override)
    before = None if row is None else {"price_override": None if old is None else money(old)}
    _audit(
        conn,
        actor,
        now,
        "doctor_service.set",
        "doctor_service",
        f"{doctor_id}:{service_id}",
        before=before,
        after=after,
    )
    return {"doctor_id": doctor_id, "service_id": service_id, **after}


def unassign_doctor_service(
    conn: Connection, actor: int, now: datetime, doctor_id: int, service_id: int
) -> dict:
    """Stop offering a service from a doctor. Refused while that doctor has confirmed
    appointments for the service that have not ended, the same rule as deactivation."""
    if not conn.execute(
        text("SELECT 1 FROM doctors WHERE id = :id FOR UPDATE"), {"id": doctor_id}
    ).scalar():
        raise _not_found("doctor", doctor_id)
    row = conn.execute(
        text("SELECT price_override FROM doctor_services WHERE doctor_id = :d AND service_id = :s"),
        {"d": doctor_id, "s": service_id},
    ).one_or_none()
    if row is None:
        raise _not_found("doctor service", f"{doctor_id}:{service_id}")
    count = conn.execute(
        text(
            "SELECT count(*) FROM appointments WHERE doctor_id = :d AND service_id = :s "
            "AND status = 'confirmed' AND end_at > :now"
        ),
        {"d": doctor_id, "s": service_id, "now": now},
    ).scalar_one()
    if count:
        raise AdminError(
            409,
            "has_upcoming_appointments",
            "Move or cancel this doctor's upcoming appointments for this service first.",
            {"upcoming_appointments": count},
        )
    conn.execute(
        text("DELETE FROM doctor_services WHERE doctor_id = :d AND service_id = :s"),
        {"d": doctor_id, "s": service_id},
    )
    _record_price(conn, actor, now, service_id, doctor_id, row.price_override, None)
    _audit(
        conn,
        actor,
        now,
        "doctor_service.unassign",
        "doctor_service",
        f"{doctor_id}:{service_id}",
        before={
            "price_override": None if row.price_override is None else money(row.price_override)
        },
        after=None,
    )
    return {"doctor_id": doctor_id, "service_id": service_id, "assigned": False}


# ---- specialties ----


def list_specialties(conn: Connection) -> list[dict[str, Any]]:
    """Each specialty's id and name, for choosing one when adding a doctor or service.
    Configuration only; read-only."""
    rows = conn.execute(text("SELECT id, name FROM specialties ORDER BY name, id")).mappings()
    return [dict(row) for row in rows]


# ---- doctors ----


def _doctor(conn: Connection, doctor_id: int, *, lock: bool = False) -> dict[str, Any]:
    row = (
        conn.execute(
            text(
                "SELECT id, branch_id, specialty_id, shift_id, display_name, bio, active "
                f"FROM doctors WHERE id = :id{' FOR UPDATE' if lock else ''}"
            ),
            {"id": doctor_id},
        )
        .mappings()
        .first()
    )
    if row is None:
        raise _not_found("doctor", doctor_id)
    return dict(row)


def list_doctors(conn: Connection, branch_id: int | None = None) -> list[dict[str, Any]]:
    ids = (
        conn.execute(
            text(
                "SELECT id FROM doctors WHERE (CAST(:b AS bigint) IS NULL OR branch_id = :b) "
                "ORDER BY display_name, id"
            ),
            {"b": branch_id},
        )
        .scalars()
        .all()
    )
    return [_doctor(conn, doctor_id) for doctor_id in ids]


def doctor_details(conn: Connection, doctor_id: int) -> dict[str, Any]:
    """A doctor with their working days (branch-local, as ``create_doctor`` stored them) and
    assigned services. Configuration only; read-only."""
    doctor = _doctor(conn, doctor_id)
    hours = conn.execute(
        text(
            "SELECT weekday, start_time, end_time FROM working_hours "
            "WHERE doctor_id = :d ORDER BY weekday"
        ),
        {"d": doctor_id},
    ).all()
    services = conn.execute(
        text(
            "SELECT s.id, s.name, s.price, ds.price_override FROM doctor_services ds "
            "JOIN services s ON s.id = ds.service_id WHERE ds.doctor_id = :d "
            "ORDER BY s.name, s.id"
        ),
        {"d": doctor_id},
    ).all()
    return {
        **doctor,
        "working_hours": [
            {"weekday": h.weekday, "start_time": _hhmm(h.start_time), "end_time": _hhmm(h.end_time)}
            for h in hours
        ],
        "services": [
            {
                "service_id": s.id,
                "name": s.name,
                "price": money(s.price),
                "price_override": None if s.price_override is None else money(s.price_override),
            }
            for s in services
        ],
    }


def create_doctor(conn: Connection, actor: int, now: datetime, data: dict[str, Any]) -> dict:
    """Add a doctor to a branch on a shift, with working hours generated from that shift."""
    _branch(conn, data["branch_id"])
    if not conn.execute(
        text("SELECT 1 FROM specialties WHERE id = :id"), {"id": data["specialty_id"]}
    ).scalar():
        raise _not_found("specialty", data["specialty_id"])
    try:
        times = shift_times(conn, data["shift_id"])
    except NotFound:
        raise _not_found("shift", data["shift_id"]) from None
    for service_id in data["service_ids"]:
        if not _service(conn, service_id)["active"]:
            raise _inactive_service(service_id)
    doctor_id = conn.execute(
        text(
            "INSERT INTO doctors (branch_id, specialty_id, shift_id, display_name, bio) "
            "VALUES (:branch_id, :specialty_id, :shift_id, :display_name, :bio) RETURNING id"
        ),
        {**data, "bio": data.get("bio")},
    ).scalar_one()
    for service_id in data["service_ids"]:
        conn.execute(
            text("INSERT INTO doctor_services (doctor_id, service_id) VALUES (:d, :s)"),
            {"d": doctor_id, "s": service_id},
        )
    # The same helper a shift change uses; a new doctor has nothing booked to conflict with.
    put_on_shift(conn, data["branch_id"], doctor_id, data["shift_id"], times, data["weekdays"], now)
    doctor = _doctor(conn, doctor_id)
    _audit(
        conn,
        actor,
        now,
        "doctor.create",
        "doctor",
        doctor_id,
        after={**doctor, "service_ids": data["service_ids"], "weekdays": data["weekdays"]},
    )
    return doctor


def _check_leaves_specialty(
    conn: Connection, now: datetime, doctor_id: int, specialty_id: int
) -> None:
    """Refuse while the doctor is still booked for, or still offers, services of a specialty.

    Appointments come first: a service cannot be unassigned until they are cleared. The caller
    holds the doctor's row lock, which booking and assigning a service also take.
    """
    ids = {"d": doctor_id, "sp": specialty_id}
    count = conn.execute(
        text(
            "SELECT count(*) FROM appointments a JOIN services s ON s.id = a.service_id "
            "WHERE a.doctor_id = :d AND s.specialty_id = :sp "
            "AND a.status = 'confirmed' AND a.end_at > :now"
        ),
        {**ids, "now": now},
    ).scalar_one()
    if count:
        raise AdminError(
            409,
            "has_upcoming_appointments",
            "Move or cancel this doctor's upcoming appointments for their current specialty first.",
            {"upcoming_appointments": count},
        )
    services = conn.execute(
        text(
            "SELECT s.id, s.name, ds.price_override FROM doctor_services ds "
            "JOIN services s ON s.id = ds.service_id "
            "WHERE ds.doctor_id = :d AND s.specialty_id = :sp ORDER BY s.name, s.id"
        ),
        ids,
    ).all()
    if services:
        raise AdminError(
            409,
            "specialty_services_assigned",
            "Unassign this doctor's services of their current specialty first.",
            {
                "services": [
                    {
                        "service_id": row.id,
                        "name": row.name,
                        "price_override": None
                        if row.price_override is None
                        else money(row.price_override),
                    }
                    for row in services
                ]
            },
        )


def update_doctor(
    conn: Connection, actor: int, now: datetime, doctor_id: int, changes: dict[str, Any]
) -> dict:
    current = _doctor(conn, doctor_id, lock=True)
    changed = {
        k: v
        for k, v in changes.items()
        if k in ("display_name", "bio", "active", "shift_id", "specialty_id") and v != current[k]
    }
    if not changed:
        return current
    if changed.get("active") is False:
        count = _upcoming(conn, now, "doctor_id", doctor_id)
        if count:
            raise AdminError(
                409,
                "has_upcoming_appointments",
                "Move or cancel this doctor's upcoming appointments first.",
                {"upcoming_appointments": count},
            )
    if "specialty_id" in changed:
        known = conn.execute(
            text("SELECT 1 FROM specialties WHERE id = :id"), {"id": changed["specialty_id"]}
        ).first()
        if known is None:
            raise _not_found("specialty", changed["specialty_id"])
        _check_leaves_specialty(conn, now, doctor_id, current["specialty_id"])
    if "shift_id" in changed:
        try:  # the staff portal's D9 rule (STF-04): refuse while appointments would be stranded
            move_to_shift(conn, current["branch_id"], doctor_id, changed["shift_id"], now)
        except NotFound:  # an unknown shift is "not found" in the usual admin shape
            raise _not_found("shift", changed["shift_id"]) from None
        except Conflicts as error:
            raise AdminError(
                409, error.code, error.message, {"conflicts": error.conflicts}
            ) from None
    fields = {k: v for k, v in changed.items() if k != "shift_id"}
    if fields:
        conn.execute(
            text(
                "UPDATE doctors SET " + ", ".join(f"{k} = :{k}" for k in fields) + " WHERE id = :id"
            ),
            {**fields, "id": doctor_id},
        )
    _audit(
        conn,
        actor,
        now,
        "doctor.update",
        "doctor",
        doctor_id,
        before={k: current[k] for k in changed},
        after=changed,
    )
    return _doctor(conn, doctor_id)


# ---- policies ----


def _policy(conn: Connection, key: str, *, lock: bool = False) -> dict[str, Any] | None:
    row = (
        conn.execute(
            text(
                "SELECT id, key, title, body, value, version, updated_by FROM policies "
                f"WHERE key = :k{' FOR UPDATE' if lock else ''}"
            ),
            {"k": key},
        )
        .mappings()
        .first()
    )
    return None if row is None else dict(row)


def list_policies(conn: Connection) -> list[dict[str, Any]]:
    keys = conn.execute(text("SELECT key FROM policies ORDER BY key")).scalars().all()
    return [_public_policy(_policy(conn, key)) for key in keys]  # type: ignore[arg-type]


def _public_policy(policy: dict[str, Any]) -> dict[str, Any]:
    return {k: policy[k] for k in ("key", "title", "body", "value", "version", "updated_by")}


def _check_policy_value(key: str, value: Any) -> None:
    rule = POLICY_RULES.get(key)
    if rule is None:
        raise AdminError(
            422, "invalid_policy", f"{key} carries text only; the backend reads no value from it."
        )
    _kind, minimum = rule
    valid = type(value) is int and minimum <= value <= MAX_POLICY_INT
    wanted = f"a whole number from {minimum} to {MAX_POLICY_INT}"
    if not valid:
        raise AdminError(422, "invalid_policy", f"{key} must be {wanted}.")


def _record_policy_version(
    conn: Connection, policy: dict[str, Any], actor: int | None, now: datetime | None
) -> None:
    conn.execute(
        text(
            "INSERT INTO policy_versions (policy_id, version, title, body, value, changed_by, "
            "changed_at) VALUES (:id, :version, :title, :body, CAST(:value AS jsonb), :by, :at) "
            "ON CONFLICT DO NOTHING"
        ),
        {
            "id": policy["id"],
            "version": policy["version"],
            "title": policy["title"],
            "body": policy["body"],
            "value": json.dumps(policy["value"]) if policy["value"] is not None else None,
            "by": actor,
            "at": now,
        },
    )


def _audited_policy(policy: dict[str, Any]) -> dict[str, Any]:
    return {k: policy[k] for k in ("title", "body", "value", "version")}


def put_policy(
    conn: Connection, actor: int, now: datetime, key: str, changes: dict[str, Any]
) -> dict:
    """Change a policy's value or text, or add a text policy. Each change is a new version."""
    if "value" in changes:
        _check_policy_value(key, changes["value"])
    current = _policy(conn, key, lock=True)
    if current is None:
        if not POLICY_KEY.match(key):
            raise AdminError(
                422, "invalid_policy", "A policy key is lowercase letters, digits and _."
            )
        needs_value = key in POLICY_RULES
        if not changes.get("title") or (needs_value and "value" not in changes):
            raise AdminError(422, "invalid_policy", "A new policy needs a title and its value.")
        if not needs_value and not changes.get("body"):
            raise AdminError(422, "invalid_policy", "A new policy needs its text.")
        conn.execute(
            text(
                "INSERT INTO policies (key, title, body, value, version, updated_by) VALUES "
                "(:k, :t, :b, CAST(:v AS jsonb), 1, :by)"
            ),
            {
                "k": key,
                "t": changes["title"],
                "b": changes.get("body"),
                "v": json.dumps(changes["value"]) if changes.get("value") is not None else None,
                "by": actor,
            },
        )
        created = _policy(conn, key)
        assert created is not None
        _record_policy_version(conn, created, actor, now)
        _audit(conn, actor, now, "policy.create", "policy", key, after=_audited_policy(created))
        return _public_policy(created)

    changed = {k: v for k, v in changes.items() if v != current[k]}
    if not changed:
        return _public_policy(current)
    _record_policy_version(conn, current, None, None)  # the original, if it had no history yet
    conn.execute(
        text(
            "UPDATE policies SET title = :t, body = :b, value = CAST(:v AS jsonb), "
            "version = version + 1, updated_by = :by WHERE id = :id"
        ),
        {
            "t": changes.get("title", current["title"]),
            "b": changes.get("body", current["body"]),
            "v": json.dumps(v)
            if (v := changes.get("value", current["value"])) is not None
            else None,
            "by": actor,
            "id": current["id"],
        },
    )
    updated = _policy(conn, key)
    assert updated is not None
    _record_policy_version(conn, updated, actor, now)
    _audit(
        conn,
        actor,
        now,
        "policy.update",
        "policy",
        key,
        before=_audited_policy(current),
        after=_audited_policy(updated),
    )
    return _public_policy(updated)


# ---- retention ----

MAX_KEEP_DAYS = 3650
# Kept until the patient deletes them or closes the account (plan section 12), never by age. The
# job has a purger for them, so having one is not enough to accept a period.
KEPT_UNTIL_DELETED = frozenset({"memory_fact"})
HANDOFF_CLASSES = ("handoff_text", "handoff_metadata")


def list_retention(conn: Connection) -> list[dict[str, Any]]:
    """Every data class with its period; `editable` is false if `set_retention` never takes one."""
    rows = conn.execute(text("SELECT data_class, keep_days FROM retention ORDER BY id"))
    return [
        {
            **r,
            "editable": r["data_class"] in retention.PURGERS
            and r["data_class"] not in KEPT_UNTIL_DELETED,
        }
        for r in rows.mappings()
    ]


def set_retention(
    conn: Connection, actor: int, now: datetime, data_class: str, keep_days: int
) -> dict[str, Any]:
    """Change how long a data class is kept, and say so when that is shorter than before."""
    locked = HANDOFF_CLASSES if data_class in HANDOFF_CLASSES else (data_class,)
    rows = conn.execute(
        text(
            "SELECT data_class, keep_days FROM retention WHERE data_class = ANY(:c) "
            "ORDER BY id FOR UPDATE"
        ),
        {"c": list(locked)},
    )
    periods = {row.data_class: row.keep_days for row in rows}
    if data_class not in periods:
        raise _not_found("data class", data_class)
    if data_class in KEPT_UNTIL_DELETED:
        raise AdminError(
            409,
            "kept_until_deleted",
            f"{data_class} is kept until the patient deletes it, so it takes no period.",
        )
    if data_class not in retention.PURGERS:
        raise AdminError(
            409,
            "retention_not_enforced",
            f"The retention job does not delete {data_class}, so it takes no period.",
        )
    before = periods[data_class]
    periods[data_class] = keep_days
    limits = {c: math.inf if days is None else days for c, days in periods.items()}
    if limits.get("handoff_text", 0) > limits.get("handoff_metadata", math.inf):
        raise AdminError(
            409,
            "handoff_text_outlives_metadata",
            "Handoff text is deleted with its ticket, so handoff_text cannot be kept longer than "
            "handoff_metadata.",
        )
    if keep_days != before:
        conn.execute(
            text("UPDATE retention SET keep_days = :k WHERE data_class = :c"),
            {"k": keep_days, "c": data_class},
        )
        _audit(
            conn,
            actor,
            now,
            "retention.update",
            "retention",
            data_class,
            before={"keep_days": before},
            after={"keep_days": keep_days},
        )
    shortened = before is None or keep_days < before  # NULL is "no limit"
    message = None
    if shortened:
        old = "no limit" if before is None else str(before)
        message = (
            f"The period was shortened from {old} to {keep_days} days. Nothing was deleted now; "
            "the next retention run deletes what is past the new period."
        )
    return {
        "data_class": data_class,
        "keep_days": keep_days,
        "shortened": shortened,
        "message": message,
    }


# ---- accounts ----


_USER_ROW = (
    "SELECT id, role, branch_id, name, email, last_login_at, "
    "(locked_until IS NOT NULL AND locked_until > :now) AS locked, active FROM users "
)


def list_users(conn: Connection, now: datetime) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            _USER_ROW
            + "WHERE role IN ('staff', 'admin', 'privacy_officer', 'agent_operator') ORDER BY id"
        ),
        {"now": now},
    ).mappings()
    return [dict(row) for row in rows]


def create_user(
    conn: Connection,
    settings: Settings,
    actor: int,
    now: datetime,
    *,
    role: str,
    email: str,
    password: str,
    branch_id: int | None,
    name: str | None,
) -> CreatedStaffUser:
    """Create a staff or admin login with a fresh TOTP secret, returned once for enrolment."""
    if branch_id is not None:
        _branch(conn, branch_id)
    created = create_staff_user(
        conn,
        settings,
        role=role,
        email=email,
        password=password,
        branch_id=branch_id,
        name=name,
    )
    # No name, email or credential goes in the audit log.
    _audit(
        conn,
        actor,
        now,
        "user.create",
        "user",
        created.user_id,
        after={"role": role, "branch_id": branch_id},
    )
    return created


def update_user(
    conn: Connection, actor: int, now: datetime, user_id: int, changes: dict[str, Any]
) -> dict[str, Any]:
    """Change a staff or admin account's role, whether it is active, or both."""
    # Every admin row is locked with the target, in one order, so two admins who remove each
    # other take turns and the second sees what the first left.
    rows = conn.execute(
        text(
            "SELECT id, role, branch_id, active FROM users "
            "WHERE id = :id OR role = 'admin' ORDER BY id FOR UPDATE"
        ),
        {"id": user_id},
    ).mappings()
    accounts = {row["id"]: dict(row) for row in rows}
    current = accounts.pop(user_id, None)
    if current is None or current["role"] not in ("staff", "admin"):
        raise _not_found("user", user_id)
    changed = {
        k: changes[k] for k in ("role", "active") if k in changes and changes[k] != current[k]
    }
    if "role" in changed:
        changed["branch_id"] = changes.get("branch_id")
    elif changes.get("branch_id", current["branch_id"]) != current["branch_id"]:
        raise AdminError(
            422, "branch_not_allowed", "A branch is changed only together with the role."
        )
    if changed:
        _check_user_change(conn, actor, current, changed, others=accounts.values())
        conn.execute(
            text(
                "UPDATE users SET " + ", ".join(f"{k} = :{k}" for k in changed) + " WHERE id = :id"
            ),
            {**changed, "id": user_id},
        )
        if changed.get("active") is False:  # signed out everywhere, at once
            conn.execute(text("DELETE FROM staff_sessions WHERE user_id = :id"), {"id": user_id})
        # No name, email or credential goes in the audit log.
        _audit(
            conn,
            actor,
            now,
            "user.update",
            "user",
            user_id,
            before={k: current[k] for k in changed},
            after=changed,
        )
    row = conn.execute(text(_USER_ROW + "WHERE id = :id"), {"now": now, "id": user_id})
    return dict(row.mappings().one())


def _check_user_change(
    conn: Connection,
    actor: int,
    current: dict[str, Any],
    changed: dict[str, Any],
    *,
    others: Iterable[dict[str, Any]],
) -> None:
    """Refuse a change to the caller's own account, one that leaves no active admin, one by a caller
    who is no longer an active admin, and a staff account without a branch that exists. ``others``
    are the other admin accounts, locked."""
    if current["id"] == actor:
        raise AdminError(
            409, "cannot_change_self", "Another admin must change your role or turn you off."
        )
    active_admins = {o["id"] for o in others if o["active"]}
    # Any change to an active admin takes them away: to staff, or to inactive. One in a temporary
    # lock still counts as active, since the lock runs out.
    if current["role"] == "admin" and current["active"] and not active_admins:
        raise AdminError(409, "last_active_admin", "This is the last active admin account.")
    if actor not in active_admins:
        raise AdminError(403, "forbidden", "Your role cannot do this.")
    if changed.get("role") == "staff":
        if changed["branch_id"] is None:
            raise AdminError(422, "branch_required", "A staff account belongs to one branch.")
        _branch(conn, changed["branch_id"])
