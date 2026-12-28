"""Admin routes: branches, shifts, doctors, services, prices, policies, retention periods
and staff accounts (plan sections 6, 9.8 and 12). Admin only; every change is audited by
``app.admin_config``.

The admin role is a configuration role: nothing here returns patient data.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, time
from decimal import Decimal
from typing import Annotated, Any, ClassVar, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)
from sqlalchemy import Connection
from sqlalchemy.exc import IntegrityError

from app import admin_config as config
from app.audit import DEFAULT_PAGE, MAX_PAGE, read_admin_audit
from app.auth.staff import MIN_PASSWORD_LENGTH
from app.auth.staff_deps import StaffSession, require_roles
from app.dashboard import clinic_dashboard
from app.reports import build_report
from app.staffed_hours import WEEKDAYS

router = APIRouter(prefix="/admin", tags=["admin"])
Admin = Annotated[StaffSession, Depends(require_roles("admin"))]

HHMM = r"^([01]\d|2[0-3]):[0-5]\d$"
HHMM_OR_END_OF_DAY = r"^(([01]\d|2[0-3]):[0-5]\d|24:00)$"
Name = Annotated[str, Field(min_length=1, max_length=200)]
Price = Annotated[Decimal, Field(ge=0, max_digits=10, decimal_places=2)]


@contextmanager
def transaction(request: Request) -> Iterator[Connection]:
    """One transaction for one change. A refusal rolls it back, so a failed change leaves
    nothing behind, not even an audit entry."""
    try:
        with request.app.state.engine.begin() as conn:
            yield conn
    except config.AdminError as error:
        raise HTTPException(
            status_code=error.status,
            detail={"code": error.code, "message": error.message, **error.extra},
        ) from None
    except IntegrityError:
        raise HTTPException(
            status_code=409,
            detail={"code": "already_exists", "message": "That name or email is already in use."},
        ) from None


@contextmanager
def read_only(request: Request) -> Iterator[Connection]:
    """A plain connection for a route that changes nothing: no write transaction is opened."""
    try:
        with request.app.state.engine.connect() as conn:
            yield conn
    except config.AdminError as error:  # e.g. a doctor that does not exist
        raise HTTPException(
            status_code=error.status,
            detail={"code": error.code, "message": error.message, **error.extra},
        ) from None


def _now(request: Request):
    return request.app.state.clock.now()


# ---- request bodies ----


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Patch(Body):
    """A partial change: only the fields sent change, and none may be empty unless listed."""

    nullable: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="after")
    def something_to_change(self) -> "Patch":
        changes = self.model_fields_set
        if not changes:
            raise ValueError("nothing to change")
        for name in changes:
            if getattr(self, name) is None and name not in self.nullable:
                raise ValueError(f"{name} cannot be empty")
        return self

    def changes(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in self.model_fields_set}


class StaffedHours(Body):
    """When the branch desk is staffed, in the format ``app.staffed_hours`` reads: ``days`` is
    ``"daily"`` or a list of ``mon`` to ``sun``; ``to`` may be ``"24:00"``; a window whose ``to``
    is before its ``from`` runs past midnight."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    days: Literal["daily"] | Annotated[list[Literal[*WEEKDAYS]], Field(min_length=1, max_length=7)]
    from_time: Annotated[str, Field(alias="from", pattern=HHMM)]
    to_time: Annotated[str, Field(alias="to", pattern=HHMM_OR_END_OF_DAY)]

    @model_validator(mode="after")
    def hours_make_sense(self) -> "StaffedHours":
        if self.from_time == self.to_time:
            raise ValueError("staffed hours cannot start and end at the same time")
        if isinstance(self.days, list) and len(set(self.days)) != len(self.days):
            raise ValueError("list each weekday once")
        return self

    def stored(self) -> dict[str, Any]:
        return self.model_dump(by_alias=True)


def _timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError("unknown time zone") from None
    return value


class BranchCreate(Body):
    name: Name
    address: Name
    phone: Annotated[str, Field(min_length=1, max_length=40)]
    emergency_contact: Annotated[str, Field(min_length=1, max_length=40)]
    timezone: str = "Asia/Kolkata"
    staffed_hours: StaffedHours | None = None

    _zone = field_validator("timezone")(_timezone)


class BranchUpdate(Patch):
    name: Name | None = None
    address: Name | None = None
    phone: Annotated[str, Field(min_length=1, max_length=40)] | None = None
    emergency_contact: Annotated[str, Field(min_length=1, max_length=40)] | None = None
    timezone: str | None = None
    staffed_hours: StaffedHours | None = None

    @field_validator("timezone")
    @classmethod
    def known_zone(cls, value: str | None) -> str | None:
        return None if value is None else _timezone(value)


class ShiftCreate(Body):
    name: Name
    start_time: Annotated[str, Field(pattern=HHMM)]
    end_time: Annotated[str, Field(pattern=HHMM)]

    @model_validator(mode="after")
    def distinct_times(self) -> "ShiftCreate":
        if self.start_time == self.end_time:
            raise ValueError("a shift cannot start and end at the same time")
        return self


class ShiftUpdate(Patch):
    name: Name | None = None
    start_time: Annotated[str, Field(pattern=HHMM)] | None = None
    end_time: Annotated[str, Field(pattern=HHMM)] | None = None


class ServiceCreate(Body):
    name: Name
    specialty_id: int
    appointment_type: Annotated[str, Field(min_length=1, max_length=50)]
    duration_min: Annotated[int, Field(gt=0, le=1440)]
    buffer_min: Annotated[int, Field(ge=0, le=1440)] = 0
    price: Price
    prep_instructions: Annotated[str, Field(max_length=2000)] | None = None


class ServiceUpdate(Patch):
    nullable: ClassVar[frozenset[str]] = frozenset({"prep_instructions"})
    name: Name | None = None
    appointment_type: Annotated[str, Field(min_length=1, max_length=50)] | None = None
    duration_min: Annotated[int, Field(gt=0, le=1440)] | None = None
    buffer_min: Annotated[int, Field(ge=0, le=1440)] | None = None
    price: Price | None = None
    prep_instructions: Annotated[str, Field(max_length=2000)] | None = None
    active: bool | None = None


class DoctorCreate(Body):
    branch_id: int
    specialty_id: int
    shift_id: int
    display_name: Name
    bio: Annotated[str, Field(max_length=2000)] | None = None
    service_ids: Annotated[list[int], Field(max_length=50)] = []
    weekdays: Annotated[
        list[Annotated[int, Field(ge=0, le=6)]], Field(min_length=1, max_length=7)
    ] = [0, 1, 2, 3, 4, 5, 6]

    @model_validator(mode="after")
    def no_repeats(self) -> "DoctorCreate":
        if len(set(self.weekdays)) != len(self.weekdays):
            raise ValueError("list each weekday once")
        if len(set(self.service_ids)) != len(self.service_ids):
            raise ValueError("list each service once")
        return self


class DoctorUpdate(Patch):
    nullable: ClassVar[frozenset[str]] = frozenset({"bio"})
    display_name: Name | None = None
    bio: Annotated[str, Field(max_length=2000)] | None = None
    active: bool | None = None
    shift_id: int | None = None
    specialty_id: int | None = None


class PriceOverride(Body):
    price_override: Price | None = None


class PolicyChange(Body):
    title: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    body: Annotated[str, Field(min_length=1, max_length=10000)] | None = None
    value: JsonValue = None

    @model_validator(mode="after")
    def something_to_change(self) -> "PolicyChange":
        if not self.model_fields_set:
            raise ValueError("send a value, a body or a title")
        for name in ("title", "body"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be empty")
        return self


class RetentionChange(Body):
    keep_days: Annotated[int, Field(strict=True, ge=1, le=config.MAX_KEEP_DAYS)]


class UserCreate(Body):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    role: Literal["staff", "admin"]  # no doctor login; the privacy officer is set up apart
    email: Annotated[str, Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+$")]
    password: Annotated[str, Field(min_length=MIN_PASSWORD_LENGTH, max_length=1024)]
    branch_id: int | None = None
    name: Annotated[str, Field(max_length=200)] | None = None

    @model_validator(mode="after")
    def branch_matches_role(self) -> "UserCreate":
        if self.role == "staff" and self.branch_id is None:
            raise ValueError("a staff account belongs to one branch")
        if self.role == "admin" and self.branch_id is not None:
            raise ValueError("an admin account belongs to no branch")
        return self


class UserUpdate(Patch):
    role: Literal["staff", "admin"] | None = None
    active: bool | None = None
    branch_id: int | None = None  # the branch of an admin who becomes staff

    @model_validator(mode="after")
    def branch_goes_with_the_staff_role(self) -> "UserUpdate":
        if self.branch_id is not None and self.role != "staff":
            raise ValueError("a branch is sent only with the staff role")
        return self


# ---- branches ----


@router.get("/branches")
def list_branches(_admin: Admin, request: Request) -> dict:
    with read_only(request) as conn:
        return {"branches": config.list_branches(conn)}


@router.post("/branches", status_code=201)
def create_branch(body: BranchCreate, admin: Admin, request: Request) -> dict:
    data = body.model_dump(exclude={"staffed_hours"})
    data["staffed_hours"] = None if body.staffed_hours is None else body.staffed_hours.stored()
    with transaction(request) as conn:
        return config.create_branch(conn, admin.user_id, _now(request), data)


@router.patch("/branches/{branch_id}")
def update_branch(branch_id: int, body: BranchUpdate, admin: Admin, request: Request) -> dict:
    changes = body.changes()
    if "staffed_hours" in changes:
        changes["staffed_hours"] = changes["staffed_hours"].stored()
    with transaction(request) as conn:
        return config.update_branch(conn, admin.user_id, _now(request), branch_id, changes)


@router.post("/branches/{branch_id}/activate")
def activate_branch(branch_id: int, admin: Admin, request: Request) -> dict:
    with transaction(request) as conn:
        return config.activate_branch(conn, admin.user_id, _now(request), branch_id)


@router.post("/branches/{branch_id}/deactivate")
def deactivate_branch(branch_id: int, admin: Admin, request: Request) -> dict:
    with transaction(request) as conn:
        return config.deactivate_branch(conn, admin.user_id, _now(request), branch_id)


# ---- shifts ----


@router.get("/shifts")
def list_shifts(_admin: Admin, request: Request) -> dict:
    with read_only(request) as conn:
        return {"shifts": config.list_shifts(conn)}


@router.post("/shifts", status_code=201)
def create_shift(body: ShiftCreate, admin: Admin, request: Request) -> dict:
    with transaction(request) as conn:
        return config.create_shift(
            conn,
            admin.user_id,
            _now(request),
            body.name,
            time.fromisoformat(body.start_time),
            time.fromisoformat(body.end_time),
        )


@router.patch("/shifts/{shift_id}")
def update_shift(shift_id: int, body: ShiftUpdate, admin: Admin, request: Request) -> dict:
    changes = {
        name: time.fromisoformat(value) if name.endswith("_time") else value
        for name, value in body.changes().items()
    }
    with transaction(request) as conn:
        return config.update_shift(conn, admin.user_id, _now(request), shift_id, changes)


# ---- services and prices ----


@router.get("/services")
def list_services(_admin: Admin, request: Request) -> dict:
    with read_only(request) as conn:
        return {"services": config.list_services(conn)}


@router.post("/services", status_code=201)
def create_service(body: ServiceCreate, admin: Admin, request: Request) -> dict:
    with transaction(request) as conn:
        return config.create_service(conn, admin.user_id, _now(request), body.model_dump())


@router.patch("/services/{service_id}")
def update_service(service_id: int, body: ServiceUpdate, admin: Admin, request: Request) -> dict:
    with transaction(request) as conn:
        return config.update_service(conn, admin.user_id, _now(request), service_id, body.changes())


@router.put("/doctors/{doctor_id}/services/{service_id}")
def set_doctor_service(
    doctor_id: int, service_id: int, body: PriceOverride, admin: Admin, request: Request
) -> dict:
    """Offer a service from a doctor. ``price_override`` null means the service price."""
    with transaction(request) as conn:
        return config.set_doctor_service(
            conn, admin.user_id, _now(request), doctor_id, service_id, body.price_override
        )


@router.delete("/doctors/{doctor_id}/services/{service_id}")
def unassign_doctor_service(
    doctor_id: int, service_id: int, admin: Admin, request: Request
) -> dict:
    """Stop offering a service from a doctor. ``404`` if they do not offer it; ``409`` while
    the doctor has upcoming confirmed appointments for it."""
    with transaction(request) as conn:
        return config.unassign_doctor_service(
            conn, admin.user_id, _now(request), doctor_id, service_id
        )


# ---- specialties ----


@router.get("/specialties")
def list_specialties(_admin: Admin, request: Request) -> dict:
    """Each specialty's id and name (configuration data only)."""
    with read_only(request) as conn:
        return {"specialties": config.list_specialties(conn)}


# ---- doctors ----


@router.get("/doctors")
def list_doctors(
    _admin: Admin, request: Request, branch_id: Annotated[int | None, Query()] = None
) -> dict:
    with read_only(request) as conn:
        return {"doctors": config.list_doctors(conn, branch_id)}


@router.get("/doctors/{doctor_id}")
def doctor_details(doctor_id: int, _admin: Admin, request: Request) -> dict:
    """One doctor with working days and assigned services (configuration data only)."""
    with read_only(request) as conn:
        return config.doctor_details(conn, doctor_id)


@router.post("/doctors", status_code=201)
def create_doctor(body: DoctorCreate, admin: Admin, request: Request) -> dict:
    with transaction(request) as conn:
        return config.create_doctor(conn, admin.user_id, _now(request), body.model_dump())


@router.patch("/doctors/{doctor_id}")
def update_doctor(doctor_id: int, body: DoctorUpdate, admin: Admin, request: Request) -> dict:
    with transaction(request) as conn:
        return config.update_doctor(conn, admin.user_id, _now(request), doctor_id, body.changes())


# ---- policies ----


@router.get("/policies")
def list_policies(_admin: Admin, request: Request) -> dict:
    with read_only(request) as conn:
        return {"policies": config.list_policies(conn)}


@router.put("/policies/{key}")
def put_policy(key: str, body: PolicyChange, admin: Admin, request: Request) -> dict:
    changes = {name: getattr(body, name) for name in body.model_fields_set}
    with transaction(request) as conn:
        return config.put_policy(conn, admin.user_id, _now(request), key, changes)


# ---- retention ----


@router.get("/retention")
def list_retention(_admin: Admin, request: Request) -> dict:
    with read_only(request) as conn:
        return {"retention": config.list_retention(conn)}


@router.put("/retention/{data_class}")
def set_retention(data_class: str, body: RetentionChange, admin: Admin, request: Request) -> dict:
    """Deletes nothing: the next retention run follows the new period."""
    with transaction(request) as conn:
        return config.set_retention(conn, admin.user_id, _now(request), data_class, body.keep_days)


# ---- accounts ----


@router.get("/users")
def list_users(_admin: Admin, request: Request) -> dict:
    with read_only(request) as conn:
        return {"users": config.list_users(conn, _now(request))}


@router.post("/users", status_code=201)
def create_user(body: UserCreate, admin: Admin, request: Request) -> dict:
    """Create a staff or admin login. The TOTP secret is in this response only: the new user
    scans it into an authenticator app, and nothing returns it again."""
    with transaction(request) as conn:
        created = config.create_user(
            conn,
            request.app.state.settings,
            admin.user_id,
            _now(request),
            role=body.role,
            email=body.email,
            password=body.password,
            branch_id=body.branch_id,
            name=body.name,
        )
    return {
        "user_id": created.user_id,
        "role": body.role,
        "branch_id": body.branch_id,
        "totp_secret": created.totp_secret,
        "provisioning_uri": created.provisioning_uri,
    }


@router.patch("/users/{user_id}")
def update_user(user_id: int, body: UserUpdate, admin: Admin, request: Request) -> dict:
    with transaction(request) as conn:
        return config.update_user(conn, admin.user_id, _now(request), user_id, body.changes())


def rollout_agents():
    from assistant.rollout import AGENT_PROMPTS

    return AGENT_PROMPTS


def _agent_state(rollout) -> dict[str, Any] | None:
    if rollout is None:
        return None
    try:
        return {
            "stable": {a: rollout.stable(a).version for a in rollout_agents()},
            "disabled": sorted(rollout.disabled),
        }
    except Exception as exc:  # unreadable shared state: say so, never guess
        return {"unreadable": type(exc).__name__}


@router.get("/monitoring")
def monitoring(request: Request, staff: Admin) -> dict[str, Any]:
    """Counts, timings and recent alert codes (plan section 13). Content-free: no message text,
    names or phone numbers exist in any of it."""
    state = request.app.state
    data = state.monitor.snapshot()
    data["agents"] = _agent_state(state.rollout)
    return data


@router.get("/dashboard")
def dashboard(request: Request, _admin: Admin) -> dict[str, Any]:
    """Dashboard counts per branch and overall. Numbers only: no appointment or patient data."""
    with read_only(request) as conn:
        return clinic_dashboard(conn, request.app.state.clock.now())


@router.get("/reports")
def reports(
    request: Request,
    staff: Admin,
    start: Annotated[date, Query()],
    end: Annotated[date, Query()],
    branch_id: Annotated[int | None, Query()] = None,
) -> dict[str, Any]:
    """Aggregate reports per branch and overall for branch-local dates [start, end) (plan 9.8).
    Counts and rates only: no patient, profile or message data is in the response."""
    if end <= start or (end - start).days > 366:
        raise HTTPException(422, "The period must run from one date up to a later date.")
    return build_report(request.app.state.engine, start, end, branch_id)


@router.get("/audit")
def audit(
    request: Request,
    _admin: Admin,
    start: Annotated[AwareDatetime | None, Query()] = None,
    end: Annotated[AwareDatetime | None, Query()] = None,
    actor: Annotated[str | None, Query(max_length=100, pattern=r"^[^\x00]+$")] = None,
    action: Annotated[str, Query(max_length=100, pattern=r"^[^\x00]*$")] = "",
    before: Annotated[int | None, Query(ge=1, le=2**63 - 1)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = DEFAULT_PAGE,
) -> dict[str, Any]:
    """Configuration changes and staff-account events, newest first (stories 60 and 142).
    ``action`` is a prefix, and ``before`` takes the previous page's ``next_before``. Rows that
    can point at a patient are not served, whatever the filters say."""
    if start is not None and end is not None and end <= start:
        raise HTTPException(422, "The period must run from one time up to a later time.")
    with read_only(request) as conn:
        return read_admin_audit(
            conn,
            start=start,
            end=end,
            actor=actor,
            action_prefix=action,
            before=before,
            limit=limit,
        )
