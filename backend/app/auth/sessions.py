from __future__ import annotations

import datetime as dt
import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import AuthSession
from app.security import hash_token


def issue_session(
    db: Session, settings: Settings, *, user_id: int, kind: str, now: dt.datetime
) -> tuple[str, AuthSession]:
    """Create a session. Returns the bearer token (shown once) and the stored row."""
    _, max_seconds = settings.session_limits(kind)
    token = secrets.token_urlsafe(32)
    row = AuthSession(
        token_hash=hash_token(token),
        user_id=user_id,
        kind=kind,
        created_at=now,
        last_seen_at=now,
        expires_at=now + dt.timedelta(seconds=max_seconds),
    )
    db.add(row)
    db.commit()
    return token, row


def resolve_session(
    db: Session, settings: Settings, token: str, now: dt.datetime
) -> AuthSession | None:
    """Return the live session for a token and slide the idle window, or None.

    A session ends when it has been idle too long or has reached its hard cap.
    """
    row = db.scalar(select(AuthSession).where(AuthSession.token_hash == hash_token(token)))
    if row is None or row.revoked_at is not None:
        return None
    idle_seconds, _ = settings.session_limits(row.kind)
    if now >= row.expires_at or (now - row.last_seen_at).total_seconds() >= idle_seconds:
        row.revoked_at = now
        db.commit()
        return None
    row.last_seen_at = now
    db.commit()
    return row


def revoke_session(db: Session, row: AuthSession, now: dt.datetime) -> None:
    row.revoked_at = now
    db.commit()
