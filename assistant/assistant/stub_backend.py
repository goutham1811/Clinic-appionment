"""A stub ``ClinicBackend`` for the spike: canned, invented data, no database.

It exists so the orchestrator and Booking Agent can be measured before the real backend API
is wired in. It does not implement the real availability, policy or pricing rules; those live
only in the clinic backend (plan 4.5, principle 7). It does enforce the two gates the agents
rely on: slot tokens must be issued to this session by ``get_availability``, and an account
has one pending hold at a time. Identity comes from the session, never from a tool argument.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from .clock import Clock

if TYPE_CHECKING:
    from .runtime import Session

BRANCH_TZ = ZoneInfo("Asia/Kolkata")
SLOT_TOKEN_TTL = timedelta(minutes=10)
HOLD_TTL = timedelta(minutes=5)
REQUEST_TTL = timedelta(minutes=10)
MAX_SLOTS = 6
MAX_RANGE_DAYS = 7
BRANCH_PHONE = "+91 00000 00001"  # a placeholder, as in the seed data

BRANCHES = {"branch-1": "Riverside Branch", "branch-2": "Hillcrest Branch"}

# slug, specialty, doctor surname, consultation fee in INR, minutes
SPECIALTIES = [
    ("general-medicine", "General Medicine", "Rao", 500, 30),
    ("pediatrics", "Pediatrics", "Iyer", 600, 30),
    ("gynecology", "Gynecology", "Menon", 800, 30),
    ("orthopedics", "Orthopedics", "Das", 800, 30),
    ("dermatology", "Dermatology", "Kapoor", 700, 30),
    ("cardiology", "Cardiology", "Nair", 1000, 30),
    ("ent", "ENT", "Bose", 600, 30),
    ("ophthalmology", "Ophthalmology", "Sethi", 600, 30),
    ("dentistry", "Dentistry", "Pillai", 500, 30),
    ("neurology", "Neurology", "Joshi", 1000, 45),
]

# Profile labels only. Names and phone numbers never reach the model (plan 8.5, gate 19).
PROFILES = [
    {"profile_id": "profile-1", "label": "Profile 1 (self)"},
    {"profile_id": "profile-2", "label": "Profile 2 (child)"},
]

# Local start times offered on every date; the real backend computes them from shifts.
SLOT_TIMES = [time(9, 0), time(9, 30), time(10, 15), time(11, 0), time(14, 30), time(15, 15),
              time(16, 0), time(18, 30)]  # fmt: skip
TIME_OF_DAY = {
    "morning": lambda t: t.hour < 12,
    "afternoon": lambda t: 12 <= t.hour < 17,
    "evening": lambda t: t.hour >= 17,
}


class BackendError(Exception):
    """A refusal the model may see, as a short code."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class _Slot:
    session_id: str
    branch_id: str
    service_id: str
    doctor_id: str
    start_utc: datetime
    expires_at: datetime


@dataclass
class _Hold:
    account_id: str
    slot: _Slot
    profile_id: str
    expires_at: datetime


@dataclass
class _Appointment:
    account_id: str
    doctor_id: str
    service_id: str
    branch_id: str
    start_utc: datetime
    status: str = "confirmed"


@dataclass
class _Request:
    """A staged cancellation or reschedule, waiting for the patient's Confirm button."""

    account_id: str
    kind: str  # "cancellation" or "reschedule"
    appointment_id: str
    new_slot: _Slot | None
    expires_at: datetime


POLICIES = {
    "cancellation": "Cancellation is free. An appointment that has started cannot be cancelled.",
    "reschedule": "An appointment can be moved up to 2 times, at least 2 hours before it starts.",
}


def local_label(start_utc: datetime) -> str:
    """Full date, weekday and branch timezone: the overnight shift crosses midnight."""
    local = start_utc.astimezone(BRANCH_TZ)
    return f"{local:%A} {local.day} {local:%B} {local.year}, {local:%H:%M} IST"


class StubBackend:
    def __init__(self, clock: Clock):
        self._clock = clock
        self._slots: dict[str, _Slot] = {}
        self._holds: dict[str, _Hold] = {}
        self._requests: dict[str, _Request] = {}
        self._appointments: dict[str, _Appointment] = {}
        self._listed: dict[str, set[str]] = {}  # session id -> appointment ids it was shown
        self._handoffs: dict[str, str] = {}
        self._counters: dict[str, int] = {}
        # Invented seed data: two appointments for account-a, one for account-b.
        start = self._clock.now() + timedelta(days=3)
        for account, slug, branch in [("account-a", "cardiology", "branch-1"),
                                      ("account-a", "dentistry", "branch-2"),
                                      ("account-b", "cardiology", "branch-1")]:  # fmt: skip
            self._appointments[self._next("appt")] = _Appointment(
                account, self._doctor_id(branch, slug), f"svc-{slug}", branch, start
            )
            start += timedelta(days=1)

    def now(self) -> datetime:
        return self._clock.now()

    def _next(self, prefix: str) -> str:
        self._counters[prefix] = self._counters.get(prefix, 0) + 1
        return f"{prefix}-{self._counters[prefix]}"

    # ------------------------------------------------------------------ reads

    def list_branches(self, session: Session) -> dict[str, Any]:
        return {"branches": [{"branch_id": k, "name": v} for k, v in BRANCHES.items()]}

    def search_services(self, session: Session, query: str, specialty: str | None = None):
        wanted = (specialty or query).lower()
        found = [
            {"service_id": f"svc-{slug}", "name": f"{name} consultation", "specialty": name}
            for slug, name, *_ in SPECIALTIES
            if wanted in name.lower() or wanted in slug or query.lower() in name.lower()
        ]
        return {"services": found}

    def get_service_details(self, session: Session, service_id: str, doctor_id: str | None = None):
        return self._service(service_id) | {"price_is_from": doctor_id is None}

    def search_doctors(
        self,
        session: Session,
        branch_id: str,
        specialty: str | None = None,
        service_id: str | None = None,
        name: str | None = None,
    ):
        if branch_id not in BRANCHES:
            raise BackendError("unknown_branch")
        found = []
        for slug, spec_name, surname, *_ in SPECIALTIES:
            if specialty and specialty.lower() not in spec_name.lower():
                continue
            if service_id and service_id != f"svc-{slug}":
                continue
            doctor_name = self._doctor_name(branch_id, surname)
            if name and name.lower() not in doctor_name.lower():
                continue
            found.append(
                {
                    "doctor_id": self._doctor_id(branch_id, slug),
                    "name": doctor_name,
                    "specialty": spec_name,
                }
            )
        return {"doctors": found}

    def get_doctor(self, session: Session, doctor_id: str):
        return self._doctor(doctor_id)

    def get_policy(self, session: Session, key: str):
        if key not in POLICIES:
            raise BackendError("unknown_policy")
        return {"key": key, "text": POLICIES[key]}

    def get_branch_info(self, session: Session, branch_id: str):
        if branch_id not in BRANCHES:
            raise BackendError("unknown_branch")
        return {"branch_id": branch_id, "name": BRANCHES[branch_id], "phone": BRANCH_PHONE}

    def get_my_appointments(self, session: Session, status: str | None = None):
        self._require_verified(session)
        mine = {
            appointment_id: a
            for appointment_id, a in self._appointments.items()
            if a.account_id == session.account_id and (status is None or a.status == status)
        }
        # Gate 2: only IDs listed here, in this session, can be staged by a write.
        self._listed.setdefault(session.session_id, set()).update(mine)
        return {"appointments": [self._appointment_view(i, a) for i, a in mine.items()]}

    def get_appointment(self, session: Session, appointment_id: str):
        self._require_verified(session)
        return self._appointment_view(appointment_id, self._owned(session, appointment_id))

    def list_my_profiles(self, session: Session):
        self._require_verified(session)
        return {"profiles": PROFILES}

    def get_availability(
        self,
        session: Session,
        branch_id: str,
        service_id: str,
        date_from: str,
        date_to: str,
        doctor_id: str | None = None,
        time_of_day: str | None = None,
    ):
        self._require_verified(session)
        if branch_id not in BRANCHES:
            raise BackendError("unknown_branch")
        slug = service_id.removeprefix("svc-")
        if slug not in {s[0] for s in SPECIALTIES}:
            raise BackendError("unknown_service")
        doctor_id = doctor_id or self._doctor_id(branch_id, slug)
        try:
            first, last = date.fromisoformat(date_from), date.fromisoformat(date_to)
        except ValueError:
            raise BackendError("invalid_date") from None
        if last < first or (last - first).days >= MAX_RANGE_DAYS:
            raise BackendError("invalid_date_range")
        keep = TIME_OF_DAY.get(time_of_day or "", lambda t: True)
        now = self.now()
        slots = []
        day = first
        while day <= last and len(slots) < MAX_SLOTS:
            for at in SLOT_TIMES:
                start = datetime.combine(day, at, tzinfo=BRANCH_TZ).astimezone(UTC)
                if start <= now or not keep(at) or len(slots) >= MAX_SLOTS:
                    continue
                token = self._next("slot")
                self._slots[token] = _Slot(
                    session.session_id,
                    branch_id,
                    service_id,
                    doctor_id,
                    start,
                    now + SLOT_TOKEN_TTL,
                )
                slots.append(
                    {"slot_token": token, "doctor_id": doctor_id, "local_label": local_label(start)}
                )
            day += timedelta(days=1)
        return {"slots": slots}

    # ----------------------------------------------------------------- writes

    def hold_slot(self, session: Session, slot_token: str, profile_id: str):
        self._require_verified(session)
        slot = self._slot_for(session, slot_token)
        if profile_id not in {p["profile_id"] for p in PROFILES}:
            raise BackendError("unknown_profile")
        self._expire_holds()
        if self._pending_for(session.account_id):
            raise BackendError("pending_action_exists")
        if any(h.slot.doctor_id == slot.doctor_id and h.slot.start_utc == slot.start_utc
               for h in self._holds.values()):  # fmt: skip
            raise BackendError("slot_taken")
        hold_id = self._next("hold")
        self._holds[hold_id] = _Hold(session.account_id, slot, profile_id, self.now() + HOLD_TTL)
        return {
            "hold_id": hold_id,
            "status": "held",
            "hold_minutes": int(HOLD_TTL.total_seconds() // 60),
        }

    def release_hold(self, session: Session, hold_id: str):
        self._require_verified(session)
        self._expire_holds()
        hold = self._holds.get(hold_id)
        if hold is None or hold.account_id != session.account_id:
            raise BackendError("unknown_hold")
        del self._holds[hold_id]
        return {"hold_id": hold_id, "status": "released"}

    def request_cancel(self, session: Session, appointment_id: str):
        self._require_verified(session)
        self._require_listed(session, appointment_id)
        self._owned(session, appointment_id)
        return self._stage(session, "cancellation", appointment_id, None)

    def request_reschedule(self, session: Session, appointment_id: str, slot_token: str):
        self._require_verified(session)
        self._require_listed(session, appointment_id)
        self._owned(session, appointment_id)
        return self._stage(
            session, "reschedule", appointment_id, self._slot_for(session, slot_token)
        )

    def create_handoff(
        self, session: Session, reason_code: str, summary: str, priority: str | None = None
    ):
        if not session.authenticated:
            return {"status": "anonymous", "branch_phone": BRANCH_PHONE, "offer": "verify_by_otp"}
        handoff_id = self._handoffs.setdefault(session.account_id, self._next("handoff"))
        return {"status": "open", "handoff_id": handoff_id}

    # ------------------------- host-only: the Confirm button's side, never an agent tool

    def confirm_booking(self, session: Session, hold_id: str) -> dict[str, str]:
        self._expire_holds()
        hold = self._holds.get(hold_id)
        if hold is None or hold.account_id != session.account_id:
            raise BackendError("unknown_hold")
        del self._holds[hold_id]
        slot = hold.slot
        appointment_id = self._next("appt")
        self._appointments[appointment_id] = _Appointment(
            hold.account_id, slot.doctor_id, slot.service_id, slot.branch_id, slot.start_utc
        )
        return {"appointment_id": appointment_id, "status": "confirmed"}

    # ------------------------------------------- server-side state the runtime may read

    def pending_action(self, session: Session) -> dict[str, str] | None:
        """The account's one pending hold or staged request, if any (plan 8.5 gates 4, 17)."""
        self._expire_holds()
        return self._pending_for(session.account_id)

    def open_handoff(self, session: Session) -> str | None:
        return self._handoffs.get(session.account_id) if session.authenticated else None

    def appointments_of(self, account_id: str) -> dict[str, str]:
        return {i: a.status for i, a in self._appointments.items() if a.account_id == account_id}

    # ------------------------------- joins used by presentation tools (never model-facing)

    def describe_slot(self, session: Session, slot_token: str) -> dict[str, str] | None:
        try:
            slot = self._slot_for(session, slot_token)
        except BackendError:
            return None
        return self._describe(slot) | {"slot_token": slot_token}

    def describe_hold(self, session: Session, hold_id: str) -> dict[str, str] | None:
        self._expire_holds()
        hold = self._holds.get(hold_id)
        if hold is None or hold.account_id != session.account_id:
            return None
        return self._describe(hold.slot) | {"hold_id": hold_id}

    # ---------------------------------------------------------------- helpers

    @staticmethod
    def _doctor_id(branch_id: str, slug: str) -> str:
        return f"doc-{slug}-{branch_id.removeprefix('branch-')}"

    @staticmethod
    def _doctor_name(branch_id: str, surname: str) -> str:
        return f"Dr. {surname}" if branch_id == "branch-1" else f"Dr. {surname} Jr."

    @staticmethod
    def _require_verified(session: Session) -> None:
        if not session.authenticated:
            raise BackendError("not_verified")

    def _slot_for(self, session: Session, slot_token: str) -> _Slot:
        slot = self._slots.get(slot_token)
        if slot is None or slot.session_id != session.session_id:
            raise BackendError("unknown_slot_token")
        if slot.expires_at <= self.now():
            raise BackendError("slot_token_expired")
        return slot

    def _owned(self, session: Session, appointment_id: str) -> _Appointment:
        """Gate 3: an appointment of another account looks exactly like one that does not exist."""
        appointment = self._appointments.get(appointment_id)
        if appointment is None or appointment.account_id != session.account_id:
            raise BackendError("unknown_appointment")
        return appointment

    def _require_listed(self, session: Session, appointment_id: str) -> None:
        """Gate 2: an ID the model made up, or never saw listed in this session, is refused."""
        if appointment_id not in self._listed.get(session.session_id, set()):
            raise BackendError("unknown_appointment")

    def _pending_for(self, account_id: str) -> dict[str, str] | None:
        now = self.now()
        for hold_id, hold in self._holds.items():
            if hold.account_id == account_id:
                return {"type": "booking", "id": hold_id}
        for request_id, request in self._requests.items():
            if request.account_id == account_id and request.expires_at > now:
                return {"type": request.kind, "id": request_id}
        return None

    def _stage(self, session: Session, kind: str, appointment_id: str, new_slot: _Slot | None):
        self._expire_holds()
        if self._pending_for(session.account_id):
            raise BackendError("pending_action_exists")
        request_id = self._next("req")
        self._requests[request_id] = _Request(
            session.account_id, kind, appointment_id, new_slot, self.now() + REQUEST_TTL
        )
        return {"request_id": request_id, "status": "staged"}

    def _appointment_view(self, appointment_id: str, a: _Appointment) -> dict[str, Any]:
        return {
            "appointment_id": appointment_id,
            "doctor_name": self._doctor(a.doctor_id)["name"],
            "service_name": self._service(a.service_id)["name"],
            "local_label": local_label(a.start_utc),
            "status": a.status,
        }

    def _expire_holds(self) -> None:
        now = self.now()
        for hold_id in [h for h, hold in self._holds.items() if hold.expires_at <= now]:
            del self._holds[hold_id]

    @staticmethod
    def _service(service_id: str) -> dict[str, Any]:
        for slug, name, _surname, fee, minutes in SPECIALTIES:
            if service_id == f"svc-{slug}":
                return {
                    "service_id": service_id,
                    "name": f"{name} consultation",
                    "duration_minutes": minutes,
                    "price_inr": fee,
                }
        raise BackendError("unknown_service")

    def _doctor(self, doctor_id: str) -> dict[str, Any]:
        for slug, spec_name, surname, *_ in SPECIALTIES:
            for branch_id in BRANCHES:
                if doctor_id == self._doctor_id(branch_id, slug):
                    return {
                        "doctor_id": doctor_id,
                        "name": self._doctor_name(branch_id, surname),
                        "specialty": spec_name,
                        "branch_id": branch_id,
                    }
        raise BackendError("unknown_doctor")

    def _describe(self, slot: _Slot) -> dict[str, str]:
        doctor = self._doctor(slot.doctor_id)
        service = self._service(slot.service_id)
        return {
            "doctor_name": doctor["name"],
            "service_name": service["name"],
            "branch_name": BRANCHES[slot.branch_id],
            "local_label": local_label(slot.start_utc),
        }
