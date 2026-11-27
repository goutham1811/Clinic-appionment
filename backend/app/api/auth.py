"""Patient login routes: request a code, verify it, read the current session."""

import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import text

from app.auth.client_ip import client_ip
from app.auth.deps import PatientSession, require_patient
from app.auth.otp import InvalidCode, OtpRateLimited, SmsFailed
from app.auth.sessions import utc_iso

router = APIRouter(prefix="/auth", tags=["auth"])

PHONE_PATTERN = re.compile(r"^\+[1-9]\d{7,14}$")


def normalise_phone(value: str) -> str:
    cleaned = re.sub(r"[\s\-()]", "", value)
    if not PHONE_PATTERN.match(cleaned):
        raise ValueError("enter the phone number with its country code, for example +91...")
    return cleaned


class OtpRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phone: str

    _phone = field_validator("phone")(normalise_phone)


class OtpVerifyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phone: str
    code: Annotated[str, ...]

    _phone = field_validator("phone")(normalise_phone)

    @field_validator("code")
    @classmethod
    def code_is_six_digits(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"\d{6}", value):
            raise ValueError("the code is six digits")
        return value


def _branch_numbers(request: Request) -> str:
    with request.app.state.engine.connect() as conn:
        phones = (
            conn.execute(text("SELECT phone FROM branches WHERE active ORDER BY id"))
            .scalars()
            .all()
        )
    return " or ".join(phones)


@router.post("/otp/request", status_code=202)
def request_otp(body: OtpRequestBody, request: Request) -> dict:
    state = request.app.state
    ip = client_ip(request, state.settings.trusted_proxy_hops)
    try:
        ttl = state.otp.request(body.phone, ip, state.clock.now())
    except OtpRateLimited as limited:
        if limited.scope == "ip":
            numbers = _branch_numbers(request)
            message = "Too many requests from this network, try again later"
            message += f" or call the branch on {numbers}." if numbers else "."
            code = "otp_ip_limit"
        else:
            message = "Too many codes requested for this number. Please try again in an hour."
            code = "otp_phone_limit"
        raise HTTPException(
            status_code=429,
            detail={"code": code, "message": message},
            headers={"Retry-After": str(int(limited.retry_after.total_seconds()))},
        ) from None
    except SmsFailed:
        raise HTTPException(
            status_code=503,
            detail={"code": "sms_unavailable", "message": "We could not send the code. Try again."},
        ) from None
    # The same answer whether or not the phone already has an account.
    return {"status": "sent", "expires_in_seconds": ttl}


@router.post("/otp/verify")
def verify_otp(body: OtpVerifyBody, request: Request) -> dict:
    state = request.app.state
    try:
        result = state.otp.verify(body.phone, body.code, state.clock.now())
    except InvalidCode:
        raise HTTPException(
            status_code=401,
            detail={"code": "invalid_code", "message": "That code is wrong or has expired."},
        ) from None
    return {
        "session_token": result.token,
        "session_id": result.session_id,
        "expires_at": utc_iso(result.expires_at),
    }


@router.get("/session")
def current_session(patient: Annotated[PatientSession, Depends(require_patient)]) -> dict:
    return {
        "session_id": patient.session_id,
        "account_id": patient.account_id,
        "expires_at": utc_iso(patient.expires_at),
    }
