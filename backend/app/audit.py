"""Writes to the audit log (plan section 12). Entries are written in the caller's transaction,
so a change and its audit entry commit together or not at all.

Keep entries free of passwords, codes, phone numbers, email addresses and message text.

``read_admin_audit`` is the admin's view of the log: configuration changes (by admins, by staff to
doctors' schedules, and by operators to the agent rollout) and staff-account events only, never a
row that can point at a patient.
"""

import json
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, text

from app.auth.sessions import utc_iso

# The only actions an admin may read, by exact name, so a new action stays hidden until someone
# has checked that its rows cannot hold patient data and added it here. Left out because they
# carry account, profile, appointment or ticket ids, phone digits or typed reasons: account.*,
# walk_in.*, privacy.*, appointment.*, booking.*, hold.*, reschedule.discarded, cancel.discarded,
# waitlist.*, handoff.*, consent.*.
# rollout.state_unreadable is left out too: it is a system fault, not a configuration change, and
# its reason comes from an exception.
ADMIN_VISIBLE_ACTIONS = (
    "admin.branch.create",
    "admin.branch.update",
    "admin.branch.activate",
    "admin.branch.deactivate",
    "admin.shift.create",
    "admin.shift.update",
    "admin.service.create",
    "admin.service.update",
    "admin.doctor_service.set",
    "admin.doctor_service.unassign",
    "admin.doctor.create",
    "admin.doctor.update",
    "admin.policy.create",
    "admin.policy.update",
    "admin.retention.update",
    "admin.user.create",
    "admin.user.update",
    "doctor.shift_changed",
    "working_hours.changed",
    "time_off.created",
    "time_off.removed",
    "rollout.canary",
    "rollout.promote",
    "rollout.rollback",
    "rollout.disable",
    "rollout.enable",
    "staff.login",
    "staff.logout",
    "staff.account_locked",
    "staff.unlock",
    "staff.break_glass_unlock",
)
# What an admin does not see in these rows' ``after``. The unlock reason is typed by a person, so it
# could name a patient (a login's reason is a code); the login's hashed IP stays in the log only.
HIDDEN_AFTER_KEYS = {"staff.break_glass_unlock": {"reason"}, "staff.login": {"ip_hash"}}
# A login with an unknown email is logged as ``unknown:<hash of the email>``. The filter compares
# this same value, so it cannot be used to confirm a hash.
SERVED_ACTOR = "CASE WHEN starts_with(actor, 'unknown:') THEN 'unknown' ELSE actor END"
DEFAULT_PAGE = 50
MAX_PAGE = 100


def write_audit(
    conn: Connection,
    *,
    actor: str,
    action: str,
    entity: str,
    entity_id: int | str | None,
    at: datetime,
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    conn.execute(
        text(
            "INSERT INTO audit_log (actor, action, entity, entity_id, before, after, at) "
            "VALUES (:actor, :action, :entity, :entity_id, CAST(:before AS jsonb), "
            "CAST(:after AS jsonb), :at)"
        ),
        {
            "actor": actor,
            "action": action,
            "entity": entity,
            "entity_id": None if entity_id is None else str(entity_id),
            "before": None if before is None else json.dumps(before),
            "after": None if after is None else json.dumps(after),
            "at": at,
        },
    )


def read_admin_audit(
    conn: Connection,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
    actor: str | None = None,
    action_prefix: str = "",
    before: int | None = None,
    limit: int = DEFAULT_PAGE,
) -> dict[str, Any]:
    """One page of the entries an admin may read, newest first, for instants [start, end).

    ``before`` is the last entry id of the previous page. The next page starts after that entry
    rather than at a row count, so entries written while an admin reads shift nothing.
    """
    filters = ["action = ANY(:actions)"]
    params: dict[str, Any] = {
        "actions": [name for name in ADMIN_VISIBLE_ACTIONS if name.startswith(action_prefix)],
        "limit": limit + 1,  # one more than asked for, to know whether there is a next page
    }
    for clause, name, value in (
        ("at >= :start", "start", start),
        ("at < :end", "end", end),
        (f"{SERVED_ACTOR} = :actor", "actor", actor),
        ("(at, id) < (SELECT at, id FROM audit_log WHERE id = :before)", "before", before),
    ):
        if value is not None:
            filters.append(clause)
            params[name] = value
    rows = conn.execute(
        text(
            f"SELECT id, at, {SERVED_ACTOR} AS actor, action, entity, entity_id, before, after "
            f"FROM audit_log WHERE {' AND '.join(filters)} ORDER BY at DESC, id DESC LIMIT :limit"
        ),
        params,
    ).all()
    entries = [_admin_entry(row) for row in rows[:limit]]
    return {
        "entries": entries,
        "next_before": entries[-1]["id"] if len(rows) > limit else None,
    }


def _admin_entry(row) -> dict[str, Any]:
    after = row.after
    hidden = HIDDEN_AFTER_KEYS.get(row.action)
    if hidden and after is not None:
        after = {key: value for key, value in after.items() if key not in hidden}
    return {
        "id": row.id,
        "at": utc_iso(row.at),
        "actor": row.actor,
        "action": row.action,
        "entity": row.entity,
        "entity_id": row.entity_id,
        "before": row.before,
        "after": after,
    }
