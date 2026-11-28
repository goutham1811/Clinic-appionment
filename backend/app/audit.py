"""Writes to the audit log (plan section 12). Entries are written in the caller's transaction,
so a change and its audit entry commit together or not at all.

Keep entries free of passwords, codes, phone numbers, email addresses and message text.
"""

import json
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, text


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
