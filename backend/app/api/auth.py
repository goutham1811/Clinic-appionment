from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import (
    AuthContext,
    client_ip,
    get_auth,
    get_db,
    get_now,
    get_settings,
    get_sms,
)
from app.auth import otp, staff
from app.auth.errors import InvalidCode, InvalidCredentials, RateLimited
from app.auth.sessions import issue_session, revoke_session
from app.config import Settings
from app.phone import normalize_phone
from app.sms import SmsProvider

router = APIRouter(prefix="/auth", tags=["auth"])


class OtpRequest(BaseModel):
    phone: str = Field(max_length=32)


class OtpVerify(BaseModel):
    phone: str = Field(max_length=32)
    code: str = Field(max_length=12)


class StaffLogin(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=256)
    totp_code: str = Field(max_length=12)


class TokenOut(BaseModel):
    token: str
    token_type: str = "bearer"
    idle_timeout_seconds: int
    max_session_seconds: int


def _phone(raw: str) -> str:
    try:
        return normalize_phone(raw)
    except ValueError:
        raise HTTPException(422, "Invalid phone number")


def _token_out(settings: Settings, token: str, kind: str) -> TokenOut:
    idle, cap = settings.session_limits(kind)
    return TokenOut(token=token, idle_timeout_seconds=idle, max_session_seconds=cap)


@router.post("/otp/request", status_code=status.HTTP_202_ACCEPTED)
def request_otp(
    body: OtpRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    sms: SmsProvider = Depends(get_sms),
    now: dt.datetime = Depends(get_now),
    ip: str = Depends(client_ip),
) -> dict:
    try:
        otp.request_otp(db, settings, sms, phone=_phone(body.phone), ip=ip, now=now)
    except RateLimited as e:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many code requests. Try again later.",
            headers={"Retry-After": str(e.retry_after)},
        )
    return {"status": "sent"}


@router.post("/otp/verify")
def verify_otp(
    body: OtpVerify,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    now: dt.datetime = Depends(get_now),
) -> TokenOut:
    try:
        user = otp.verify_otp(db, settings, phone=_phone(body.phone), code=body.code, now=now)
    except InvalidCode:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired code")
    token, _ = issue_session(db, settings, user_id=user.id, kind="patient", now=now)
    return _token_out(settings, token, "patient")


@router.post("/staff/login")
def staff_login(
    body: StaffLogin,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    now: dt.datetime = Depends(get_now),
) -> TokenOut:
    try:
        user = staff.staff_login(
            db, settings, email=body.email, password=body.password, totp_code=body.totp_code, now=now
        )
    except InvalidCredentials:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid credentials")
    token, _ = issue_session(db, settings, user_id=user.id, kind="staff", now=now)
    return _token_out(settings, token, "staff")


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(
    ctx: AuthContext = Depends(get_auth),
    db: Session = Depends(get_db),
    now: dt.datetime = Depends(get_now),
) -> Response:
    revoke_session(db, ctx.session, now)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me")
def me(ctx: AuthContext = Depends(get_auth)) -> dict:
    return {"user_id": ctx.user.id, "role": ctx.user.role, "branch_id": ctx.user.branch_id}
