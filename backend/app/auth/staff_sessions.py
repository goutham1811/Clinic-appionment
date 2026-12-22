"""Staff, admin and privacy-officer sessions (plan section 12, D21): a 30-minute sliding idle
timeout. A new login always starts a new session; there is no remembered device.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import Connection, Engine, text

from app.auth.crypto import hash_token, new_token
from app.auth.sessions import IDLE_TIMEOUT, SessionExpired, Unauthenticated

__all__ = [
    "IDLE_TIMEOUT",
    "StaffSession",
    "create_staff_session",
    "delete_staff_session",
    "resolve_staff_session",
]


@dataclass(frozen=True)
class StaffSession:
    """Who is calling. Identity and role come only from here, never from a request argument."""

    session_id: int
    user_id: int
    role: str
    branch_id: int | None


def create_staff_session(conn: Connection, user_id: int, now: datetime) -> tuple[str, int]:
    token = new_token()
    session_id = conn.execute(
        text(
            "INSERT INTO staff_sessions (token_hash, user_id, created_at, last_seen_at) "
            "VALUES (:t, :u, :now, :now) RETURNING id"
        ),
        {"t": hash_token(token), "u": user_id, "now": now},
    ).scalar_one()
    return token, session_id


def delete_staff_session(conn: Connection, session_id: int) -> bool:
    """End one session. False when it had already ended."""
    result = conn.execute(text("DELETE FROM staff_sessions WHERE id = :id"), {"id": session_id})
    return result.rowcount == 1


def resolve_staff_session(engine: Engine, token: str, now: datetime) -> StaffSession:
    """Find the session for a token and slide its idle timer. Raises if it is not usable."""
    with engine.begin() as conn:
        row = conn.execute(
            text(
                "SELECT s.id, s.last_seen_at, u.id AS user_id, u.role, u.branch_id, "
                "u.locked_until, u.active FROM staff_sessions s JOIN users u ON u.id = s.user_id "
                "WHERE s.token_hash = :t FOR UPDATE OF s"
            ),
            {"t": hash_token(token)},
        ).one_or_none()
        if row is None or not row.active:
            raise Unauthenticated
        if row.locked_until is not None and row.locked_until > now:
            raise Unauthenticated
        expired = now - row.last_seen_at >= IDLE_TIMEOUT
        if expired:
            conn.execute(text("DELETE FROM staff_sessions WHERE id = :id"), {"id": row.id})
        else:
            conn.execute(
                text("UPDATE staff_sessions SET last_seen_at = :now WHERE id = :id"),
                {"now": now, "id": row.id},
            )
    if expired:
        raise SessionExpired
    return StaffSession(row.id, row.user_id, row.role, row.branch_id)
