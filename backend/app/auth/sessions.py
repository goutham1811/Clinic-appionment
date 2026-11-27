"""Patient sessions (plan section 12, D31): 30-minute sliding idle timeout, 12-hour hard cap,
no remembered devices. A new login always starts a new session.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import Connection, Engine, text

from app.auth.crypto import hash_token, new_token

IDLE_TIMEOUT = timedelta(minutes=30)
HARD_CAP = timedelta(hours=12)


class Unauthenticated(Exception):
    """No session, or a token the server does not know."""


class SessionExpired(Exception):
    """The session existed but passed its idle timeout or the hard cap."""


@dataclass(frozen=True)
class PatientSession:
    """Who is calling. Identity comes only from here, never from a tool argument."""

    session_id: int
    account_id: int
    expires_at: datetime  # the hard cap


def utc_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def create_session(conn: Connection, account_id: int, now: datetime) -> tuple[str, int, datetime]:
    token = new_token()
    session_id = conn.execute(
        text(
            "INSERT INTO patient_sessions (token_hash, account_id, created_at, last_seen_at) "
            "VALUES (:t, :a, :now, :now) RETURNING id"
        ),
        {"t": hash_token(token), "a": account_id, "now": now},
    ).scalar_one()
    return token, session_id, now + HARD_CAP


def resolve_session(engine: Engine, token: str, now: datetime) -> PatientSession:
    """Find the session for a token and slide its idle timer. Raises if it is not usable."""
    with engine.begin() as conn:
        row = conn.execute(
            text(
                "SELECT id, account_id, created_at, last_seen_at FROM patient_sessions "
                "WHERE token_hash = :t FOR UPDATE"
            ),
            {"t": hash_token(token)},
        ).one_or_none()
        if row is None:
            raise Unauthenticated
        if now - row.last_seen_at >= IDLE_TIMEOUT or now - row.created_at >= HARD_CAP:
            expired = True
        else:
            expired = False
            conn.execute(
                text("UPDATE patient_sessions SET last_seen_at = :now WHERE id = :id"),
                {"now": now, "id": row.id},
            )
            conn.execute(
                text("UPDATE patient_accounts SET last_seen_at = :now WHERE id = :a"),
                {"now": now, "a": row.account_id},
            )
    if expired:
        raise SessionExpired
    return PatientSession(row.id, row.account_id, row.created_at + HARD_CAP)
