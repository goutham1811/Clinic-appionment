from __future__ import annotations

import datetime as dt

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.audit import audit
from app.auth.errors import InvalidCredentials
from app.config import Settings
from app.models import User
from app.security import match_totp, verify_dummy, verify_password

STAFF_ROLES = ("staff", "admin", "privacy_officer")


def staff_login(
    db: Session,
    settings: Settings,
    *,
    email: str,
    password: str,
    totp_code: str,
    now: dt.datetime,
) -> User:
    """Email, password and TOTP are all required. Every failure looks the same to the caller.

    Failures are written to the audit log. After max_failed_logins the account is locked.
    """
    user = db.scalar(
        select(User).where(func.lower(User.email) == email.strip().lower(), User.role.in_(STAFF_ROLES))
    )
    if user is None:
        verify_dummy(password)
        audit(db, actor="anonymous", action="login_failed", entity="user", entity_id=None, at=now,
              after={"reason": "unknown_user"})
        db.commit()
        raise InvalidCredentials()

    actor = f"user:{user.id}"
    if user.locked_until is not None and now < user.locked_until:
        audit(db, actor=actor, action="login_blocked", entity="user", entity_id=user.id, at=now,
              after={"reason": "locked"})
        db.commit()
        raise InvalidCredentials()

    password_ok = bool(user.password_hash) and verify_password(user.password_hash, password)
    if not user.mfa_secret:
        # MFA is mandatory: an account with no enrolled TOTP secret cannot log in at all.
        audit(db, actor=actor, action="login_failed", entity="user", entity_id=user.id, at=now,
              after={"reason": "mfa_not_enrolled"})
        db.commit()
        raise InvalidCredentials()
    step = match_totp(user.mfa_secret, totp_code, now.timestamp(), user.mfa_last_step)

    if not password_ok or step is None:
        user.failed_logins += 1
        reason = "bad_password" if not password_ok else "bad_totp"
        audit(db, actor=actor, action="login_failed", entity="user", entity_id=user.id, at=now,
              after={"reason": reason})
        if user.failed_logins >= settings.max_failed_logins:
            user.locked_until = now + dt.timedelta(seconds=settings.lockout_seconds)
            user.failed_logins = 0
            audit(db, actor=actor, action="account_locked", entity="user", entity_id=user.id, at=now)
        db.commit()
        raise InvalidCredentials()

    user.failed_logins = 0
    user.locked_until = None
    user.mfa_last_step = step  # the same code cannot be used twice
    user.last_login_at = now
    audit(db, actor=actor, action="login_success", entity="user", entity_id=user.id, at=now)
    db.commit()
    return user
