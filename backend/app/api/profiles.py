"""Patient profile routes: list, read and add profiles, and the refusal of phone changes.

Every route needs a verified patient session; the account comes from the session, never from
the request. Names are not returned: a profile is shown as a label such as "Profile 1 (child)".
"""

from datetime import date, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Connection

from app.api.deps import db_conn
from app.auth.deps import PatientSession, require_patient
from app.auth.sessions import utc_iso
from app.consent import set_sms_consent, sms_consent
from app.profiles import (
    AccountNotVerified,
    GuardianConsentRequired,
    MinorMustBeDependent,
    Profile,
    ProfileNotFound,
    SelfProfileExists,
    create_profile,
    get_profile,
    list_profiles,
)

router = APIRouter(tags=["profiles"])

Patient = Annotated[PatientSession, Depends(require_patient)]


class ProfileIn(BaseModel):
    """What a guardian or patient fills in. Whether the profile is a minor is decided by the
    server from the date of birth; the client cannot send it (or a consent time)."""

    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, Field(min_length=1, max_length=100)]
    relationship: Literal["self", "child", "spouse", "other"]
    date_of_birth: date
    guardian_consent: bool = False

    @field_validator("name")
    @classmethod
    def name_is_given(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("a name is required")
        return value

    @field_validator("date_of_birth")
    @classmethod
    def birth_date_is_plausible(cls, value: date) -> date:
        if value.year < 1900:
            raise ValueError("check the date of birth")
        return value


class ProfileOut(BaseModel):
    id: int
    label: str
    relationship: str
    is_minor: bool
    guardian_consent_at: str | None
    preferred_branch_id: int | None


class PhoneBody(BaseModel):
    model_config = ConfigDict(extra="allow")


def _out(profile: Profile) -> ProfileOut:
    consent = profile.guardian_consent_at
    return ProfileOut(
        id=profile.id,
        label=profile.label,
        relationship=profile.relationship,
        is_minor=profile.is_minor,
        guardian_consent_at=None if consent is None else utc_iso(consent),
        preferred_branch_id=profile.preferred_branch_id,
    )


def _refuse(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message})


@router.get("/profiles")
def my_profiles(
    patient: Patient, request: Request, conn: Annotated[Connection, Depends(db_conn)]
) -> dict:
    now = request.app.state.clock.now()
    return {"profiles": [_out(p) for p in list_profiles(conn, patient.account_id, now)]}


@router.get("/profiles/{profile_id}", response_model=ProfileOut)
def my_profile(
    profile_id: int,
    patient: Patient,
    request: Request,
    conn: Annotated[Connection, Depends(db_conn)],
) -> ProfileOut:
    now = request.app.state.clock.now()
    try:
        return _out(get_profile(conn, patient.account_id, profile_id, now))
    except ProfileNotFound:
        raise HTTPException(
            status_code=404, detail={"code": "not_found", "message": "No such profile."}
        ) from None


@router.post("/profiles", status_code=201, response_model=ProfileOut)
def add_profile(body: ProfileIn, patient: Patient, request: Request) -> ProfileOut:
    state = request.app.state
    now: datetime = state.clock.now()
    if body.date_of_birth > now.date():
        raise _refuse(422, "invalid_date_of_birth", "The date of birth cannot be in the future.")
    try:
        profile = create_profile(
            state.engine,
            patient.account_id,
            name=body.name,
            relationship=body.relationship,
            date_of_birth=body.date_of_birth,
            guardian_consent=body.guardian_consent,
            now=now,
        )
    except AccountNotVerified:
        raise _refuse(
            403, "account_not_verified", "Please verify your phone number first."
        ) from None
    except GuardianConsentRequired:
        raise _refuse(
            422,
            "guardian_consent_required",
            "A guardian must confirm consent to add a child.",
        ) from None
    except MinorMustBeDependent:
        raise _refuse(
            422,
            "minor_must_be_dependent",
            "A child can only be added as a dependent under a parent or guardian's account.",
        ) from None
    except SelfProfileExists:
        raise _refuse(
            409, "self_profile_exists", "This account already has its own profile."
        ) from None
    return _out(profile)


@router.put("/account/phone")
def change_phone(_body: PhoneBody, _patient: Patient) -> dict:
    """A patient, or anything acting for one, can never change the phone number (D23). Only the
    front desk does it, after an in-person check."""
    raise _refuse(
        403,
        "phone_change_in_person",
        "A phone number can only be changed at the front desk, in person.",
    )


@router.get("/account/consent")
def my_consent(request: Request, patient: Patient) -> dict:
    with request.app.state.engine.connect() as conn:
        return {"sms": sms_consent(conn, patient.account_id)}


@router.put("/account/consent/sms")
def give_sms_consent(request: Request, patient: Patient) -> dict:
    """Consent to confirmation and reminder SMS (plan section 12)."""
    state = request.app.state
    return {"sms": set_sms_consent(state.engine, patient.account_id, True, state.clock.now())}


@router.delete("/account/consent/sms")
def withdraw_sms_consent(request: Request, patient: Patient) -> dict:
    """Withdrawing takes the same one call as giving, and reminders stop at once (PRV-11)."""
    state = request.app.state
    return {"sms": set_sms_consent(state.engine, patient.account_id, False, state.clock.now())}
