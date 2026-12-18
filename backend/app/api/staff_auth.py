"""Staff, admin and privacy-officer routes: login, logout, session, unlock, break-glass, alerts."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.auth.client_ip import client_ip
from app.auth.staff import (
    BREAK_GLASS_REASON_MIN_LENGTH,
    BreakGlassRefused,
    InvalidLogin,
    SelfUnlockRefused,
    UserNotFound,
)
from app.auth.staff_deps import StaffSession, require_roles, require_staff_session

router = APIRouter(prefix="/staff", tags=["staff"])

Admin = Annotated[StaffSession, Depends(require_roles("admin"))]
PrivacyOfficer = Annotated[StaffSession, Depends(require_roles("privacy_officer"))]


_CODE_SEPARATORS = str.maketrans("", "", " -")


class LoginBody(BaseModel):
    """The code is required: a password alone is never enough (D21)."""

    model_config = ConfigDict(extra="forbid")
    email: Annotated[str, Field(min_length=3, max_length=254)]
    password: Annotated[str, Field(min_length=1, max_length=1024)]
    totp_code: Annotated[str, Field(max_length=32)]


class BreakGlassBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: Annotated[
        str,
        Field(
            max_length=500,
            description=(
                f"Why access is needed: a ticket number or a plain sentence, at least "
                f"{BREAK_GLASS_REASON_MIN_LENGTH} characters. Do not paste personal data "
                "(names, phone numbers, health details); the reason is kept in the audit log."
            ),
        ),
    ]

    @field_validator("reason")
    @classmethod
    def reason_is_given(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("a reason is required")
        if len(value) < BREAK_GLASS_REASON_MIN_LENGTH:
            raise ValueError(
                f"the reason must be at least {BREAK_GLASS_REASON_MIN_LENGTH} characters"
            )
        return value


def _normalise_code(code: str) -> str:
    """An authenticator app shows ``215 649``: drop spaces and dashes before the check.

    The result goes only to the code check; a wrong code is refused exactly as before.
    """
    return code.strip().translate(_CODE_SEPARATORS)


def _not_found() -> HTTPException:
    return HTTPException(
        status_code=404, detail={"code": "not_found", "message": "No such staff account."}
    )


@router.post("/auth/login")
def login(body: LoginBody, request: Request) -> dict:
    state = request.app.state
    try:
        result = state.staff_auth.login(
            body.email,
            body.password,
            _normalise_code(body.totp_code),
            client_ip(request, state.settings.trusted_proxy_hops),
            state.clock.now(),
        )
    except InvalidLogin:
        # One answer for every failure, a locked account included.
        raise HTTPException(
            status_code=401,
            detail={"code": "invalid_credentials", "message": "Email, password or code is wrong."},
        ) from None
    return {
        "session_token": result.token,
        "session_id": result.session_id,
        "user_id": result.user_id,
        "role": result.role,
        "branch_id": result.branch_id,
        "idle_timeout_seconds": result.idle_timeout_seconds,
    }


@router.get("/auth/session")
def current_session(session: Annotated[StaffSession, Depends(require_staff_session)]) -> dict:
    return {
        "session_id": session.session_id,
        "user_id": session.user_id,
        "role": session.role,
        "branch_id": session.branch_id,
    }


@router.post("/auth/logout", status_code=204)
def logout(
    session: Annotated[StaffSession, Depends(require_staff_session)], request: Request
) -> None:
    state = request.app.state
    state.staff_auth.logout(session, state.clock.now())


@router.post("/users/{user_id}/unlock")
def unlock_user(user_id: int, admin: Admin, request: Request) -> dict:
    state = request.app.state
    try:
        state.staff_auth.unlock(admin, user_id, state.clock.now())
    except SelfUnlockRefused:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "cannot_unlock_self",
                "message": "Another admin must unlock your account.",
            },
        ) from None
    except UserNotFound:
        raise _not_found() from None
    return {"status": "unlocked"}


@router.post("/users/{user_id}/break-glass-unlock")
def break_glass_unlock(
    user_id: int, body: BreakGlassBody, officer: PrivacyOfficer, request: Request
) -> dict:
    state = request.app.state
    try:
        state.staff_auth.break_glass_unlock(officer, user_id, body.reason, state.clock.now())
    except UserNotFound:
        raise _not_found() from None
    except BreakGlassRefused as refused:
        raise HTTPException(
            status_code=409,
            detail={
                "code": refused.code,
                "message": "Break-glass unlock is only for the last admin account.",
            },
        ) from None
    return {"status": "unlocked"}


@router.get("/alerts")
def list_alerts(_admin: Admin, request: Request) -> dict:
    return {"alerts": request.app.state.staff_auth.list_alerts()}
