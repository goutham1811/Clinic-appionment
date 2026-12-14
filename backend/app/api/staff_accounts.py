"""Front-desk routes for walk-in profiles and in-person phone changes (plan sections 9.7, 12).

Front desk only: admins hold no patient-level access (plan section 3), so ``admin`` is refused.
The acting staff member comes from the session, never from the request.
"""

import re
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.api.auth import normalise_phone
from app.auth.otp import SmsFailed
from app.auth.staff_deps import StaffSession, require_roles
from app.profiles import MinorMustBeDependent
from app.staff_accounts import (
    AccountNotFound,
    PhoneHasAccount,
    ReadBackInvalid,
    ReadBackRateLimited,
)

router = APIRouter(prefix="/staff", tags=["staff"])

FrontDesk = Annotated[StaffSession, Depends(require_roles("staff"))]


class ReadBackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phone: str

    _phone = field_validator("phone")(normalise_phone)


class WalkInBody(BaseModel):
    """A walk-in has no guardian-consent field: a minor is never a walk-in."""

    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, Field(min_length=1, max_length=100)]
    date_of_birth: date
    phone: str | None = None
    read_back_code: str | None = None

    @field_validator("name")
    @classmethod
    def name_is_given(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("a name is required")
        return value

    @field_validator("phone")
    @classmethod
    def phone_is_valid(cls, value: str | None) -> str | None:
        return None if value is None else normalise_phone(value)

    @field_validator("read_back_code")
    @classmethod
    def code_is_six_digits(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not re.fullmatch(r"\d{6}", value):
            raise ValueError("the code is six digits")
        return value

    @model_validator(mode="after")
    def code_needs_a_phone(self) -> "WalkInBody":
        if self.read_back_code is not None and self.phone is None:
            raise ValueError("a code can only be sent with a phone number")
        return self

    @field_validator("date_of_birth")
    @classmethod
    def birth_date_is_plausible(cls, value: date) -> date:
        if value.year < 1900:
            raise ValueError("check the date of birth")
        return value


class PhoneChangeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    phone: str
    in_person_check: bool  # staff confirm they checked the person in person

    _phone = field_validator("phone")(normalise_phone)

    @field_validator("in_person_check")
    @classmethod
    def check_was_done(cls, value: bool) -> bool:
        if not value:
            raise ValueError("a phone number is changed only after an in-person check")
        return value


def _refuse(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


def _phone_has_account() -> HTTPException:
    return _refuse(409, "phone_has_account", "That number already belongs to an account.")


@router.post("/walk-ins/read-back", status_code=202)
def request_read_back(body: ReadBackBody, staff: FrontDesk, request: Request) -> dict:
    state = request.app.state
    try:
        ttl = state.staff_accounts.request_read_back(staff, body.phone, state.clock.now())
    except PhoneHasAccount:
        raise _phone_has_account() from None
    except ReadBackRateLimited as limited:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "read_back_limit",
                "message": "Too many codes were sent to this number. Try again later.",
            },
            headers={"Retry-After": str(int(limited.retry_after.total_seconds()))},
        ) from None
    except SmsFailed:
        raise _refuse(503, "sms_unavailable", "We could not send the code. Try again.") from None
    return {"status": "sent", "expires_in_seconds": ttl}


@router.post("/walk-ins", status_code=201)
def create_walk_in(body: WalkInBody, staff: FrontDesk, request: Request) -> dict:
    state = request.app.state
    if body.date_of_birth > state.clock.now().date():
        raise _refuse(422, "invalid_date_of_birth", "The date of birth cannot be in the future.")
    try:
        walk_in = state.staff_accounts.create_walk_in(
            staff,
            name=body.name,
            date_of_birth=body.date_of_birth,
            phone=body.phone,
            code=body.read_back_code,
            now=state.clock.now(),
        )
    except MinorMustBeDependent:
        raise _refuse(
            422,
            "minor_must_be_dependent",
            "A child can only be added as a dependent under a parent or guardian's account.",
        ) from None
    except ReadBackInvalid:
        raise _refuse(
            422,
            "read_back_code_invalid",
            "The code is wrong or has expired. Ask for a new code, or add the patient "
            "without a phone number.",
        ) from None
    except PhoneHasAccount:
        raise _phone_has_account() from None
    return {
        "account_id": walk_in.account_id,
        "profile_id": walk_in.profile_id,
        "phone_verified": walk_in.phone_verified,
        "staff_only": walk_in.staff_only,
    }


@router.post("/accounts/{account_id}/phone")
def change_phone(
    account_id: int, body: PhoneChangeBody, staff: FrontDesk, request: Request
) -> dict:
    state = request.app.state
    try:
        state.staff_accounts.change_phone(staff, account_id, body.phone, state.clock.now())
    except AccountNotFound:
        raise _refuse(404, "not_found", "No such account.") from None
    except PhoneHasAccount:
        raise _phone_has_account() from None
    return {"status": "changed"}
