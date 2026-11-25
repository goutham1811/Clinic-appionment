from __future__ import annotations

import datetime as dt
import hmac
import secrets

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.audit import audit
from app.auth.errors import InvalidCode, RateLimited
from app.config import Settings
from app.models import OtpCode, PatientAccount, User
from app.security import hash_otp
from app.sms import SmsProvider

HOUR = dt.timedelta(hours=1)


def _retry_after(db: Session, column, value: str, now: dt.datetime) -> int:
    oldest = db.scalar(
        select(func.min(OtpCode.created_at)).where(column == value, OtpCode.created_at > now - HOUR)
    )
    return int((oldest + HOUR - now).total_seconds()) if oldest else 3600


def request_otp(
    db: Session, settings: Settings, sms: SmsProvider, *, phone: str, ip: str, now: dt.datetime
) -> None:
    """Send a code. Limits: per phone and per IP per hour. Same behaviour for known and unknown numbers."""
    window = now - HOUR
    by_phone = db.scalar(
        select(func.count())
        .select_from(OtpCode)
        .where(OtpCode.phone == phone, OtpCode.created_at > window)
    )
    if by_phone >= settings.otp_max_per_phone_per_hour:
        raise RateLimited(_retry_after(db, OtpCode.phone, phone, now))
    by_ip = db.scalar(
        select(func.count()).select_from(OtpCode).where(OtpCode.ip == ip, OtpCode.created_at > window)
    )
    if by_ip >= settings.otp_max_per_ip_per_hour:
        raise RateLimited(_retry_after(db, OtpCode.ip, ip, now))

    code = f"{secrets.randbelow(10**6):06d}"
    db.add(
        OtpCode(
            phone=phone,
            ip=ip,
            code_hash=hash_otp(settings.secret_key, phone, code),
            created_at=now,
            expires_at=now + dt.timedelta(seconds=settings.otp_ttl_seconds),
        )
    )
    db.commit()
    minutes = settings.otp_ttl_seconds // 60
    sms.send(phone, f"Your clinic verification code is {code}. It expires in {minutes} minutes.")


def verify_otp(
    db: Session, settings: Settings, *, phone: str, code: str, now: dt.datetime
) -> User:
    """Check the latest live code for the phone. Creates the patient user and account on first success."""
    row = db.scalar(
        select(OtpCode)
        .where(OtpCode.phone == phone, OtpCode.consumed_at.is_(None))
        .order_by(OtpCode.created_at.desc(), OtpCode.id.desc())
        .limit(1)
    )
    if row is None or now >= row.expires_at or row.attempts >= settings.otp_max_attempts:
        raise InvalidCode()
    expected = hash_otp(settings.secret_key, phone, (code or "").strip())
    if not hmac.compare_digest(row.code_hash, expected):
        row.attempts += 1
        db.commit()
        raise InvalidCode()
    row.consumed_at = now

    user = db.scalar(select(User).where(User.phone == phone, User.role == "patient"))
    if user is None:
        user = User(role="patient", phone=phone, created_at=now)
        db.add(user)
        db.flush()
    account = db.scalar(select(PatientAccount).where(PatientAccount.phone == phone))
    if account is None:
        account = PatientAccount(user_id=user.id, phone=phone, verified=True, created_at=now)
        db.add(account)
    else:  # e.g. a staff-created walk-in account (merge rules arrive in issue #5)
        account.user_id = account.user_id or user.id
        account.verified = True
    account.last_seen_at = now
    db.flush()
    audit(db, actor=f"user:{user.id}", action="otp_login", entity="user", entity_id=user.id, at=now)
    db.commit()
    return user
