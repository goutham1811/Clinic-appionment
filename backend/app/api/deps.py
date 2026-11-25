from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.sessions import resolve_session
from app.clock import Clock
from app.config import Settings
from app.models import AuthSession, PatientAccount, User
from app.sms import SmsProvider

bearer = HTTPBearer(auto_error=False)


def get_db(request: Request) -> Iterator[Session]:
    session = request.app.state.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_clock(request: Request) -> Clock:
    return request.app.state.clock


def get_sms(request: Request) -> SmsProvider:
    return request.app.state.sms


def get_now(clock: Clock = Depends(get_clock)) -> dt.datetime:
    return clock.now()


def client_ip(request: Request) -> str:
    # Behind a proxy, run uvicorn with --proxy-headers and --forwarded-allow-ips set to the proxy.
    return request.client.host if request.client else "unknown"


@dataclass
class AuthContext:
    session: AuthSession
    user: User


def _unauthorized() -> HTTPException:
    return HTTPException(
        status.HTTP_401_UNAUTHORIZED, "Not authenticated", headers={"WWW-Authenticate": "Bearer"}
    )


def get_auth(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    now: dt.datetime = Depends(get_now),
) -> AuthContext:
    if creds is None:
        raise _unauthorized()
    row = resolve_session(db, settings, creds.credentials, now)
    if row is None:
        raise _unauthorized()
    user = db.get(User, row.user_id)
    if user is None:
        raise _unauthorized()
    return AuthContext(session=row, user=user)


@dataclass
class PatientContext:
    user: User
    account: PatientAccount


def require_patient(ctx: AuthContext = Depends(get_auth), db: Session = Depends(get_db)) -> PatientContext:
    if ctx.user.role != "patient":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Patients only")
    account = db.scalar(select(PatientAccount).where(PatientAccount.user_id == ctx.user.id))
    if account is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "No patient account")
    return PatientContext(user=ctx.user, account=account)


def require_staff(ctx: AuthContext = Depends(get_auth)) -> User:
    """Front desk only. Admins are configuration-only and never see patient-level data."""
    if ctx.user.role != "staff":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Front desk staff only")
    return ctx.user


def require_admin(ctx: AuthContext = Depends(get_auth)) -> User:
    if ctx.user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Admins only")
    return ctx.user


def require_branch(user: User, branch_id: int) -> None:
    """Staff may touch only their own branch."""
    if user.branch_id != branch_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Not your branch")
