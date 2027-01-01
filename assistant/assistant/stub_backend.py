"""A stub ``ClinicBackend`` for the spike: canned, invented data, no database.

It exists so the orchestrator and Booking Agent can be measured before the real backend API
is wired in. It does not implement the real availability, policy or pricing rules; those live
only in the clinic backend (plan 4.5, principle 7). It does enforce the two gates the agents
rely on: slot tokens must be issued to this session by ``get_availability``, and an account
has one pending hold at a time. Identity comes from the session, never from a tool argument.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from .clock import Clock
from .stub_handoffs import HandoffDesk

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

# Invented names and phones, kept host-side. The UI cards may show them; a model never does
# (plan 8.5 gate 19, D28). ``private_terms`` hands them to the redactor, nothing else reads them.
PRIVATE = {
    "account-a": {
        "account_name": "Asha Verma",
        "phone": "+91 90000 11111",
        "profiles": {"profile-1": "Asha Verma", "profile-2": "Kiran Verma"},
    },
    "account-b": {
        "account_name": "Tara Bhatt",
        "phone": "+91 90000 22222",
        "profiles": {"profile-1": "Tara Bhatt", "profile-2": "Ishan Bhatt"},
    },
}

# Local start times offered on every date; the real backend computes them from shifts.
SLOT_TIMES = [time(9, 0), time(9, 30), time(10, 15), time(11, 0), time(14, 30), time(15, 15),
              time(16, 0), time(18, 30)]  # fmt: skip
# Only General Medicine has an overnight shift (22:00 to 06:00); every other specialty is day
# shift. The overnight times that fall after midnight belong to the shift that began the evening
# before, and their label states the full date (plan section 6, D1).
OVERNIGHT_SPECIALTIES = {"general-medicine"}
NIGHT_TIMES = [
    (time(22, 30), 0),
    (time(23, 30), 0),
    (time(0, 30), 1),
    (time(2, 0), 1),
    (time(4, 30), 1),
]  # fmt: skip: (local time, days after the shift's date)
TIME_OF_DAY = {
    "morning": lambda t: 6 <= t.hour < 12,
    "afternoon": lambda t: 12 <= t.hour < 17,
    "evening": lambda t: 17 <= t.hour < 22,
    "night": lambda t: t.hour >= 22 or t.hour < 6,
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
    profile_id: str | None = None
    reschedule_count: int = 0


@dataclass
class _Request:
    """A staged cancellation or reschedule, waiting for the patient's Confirm button."""

    account_id: str
    kind: str  # "cancellation" or "reschedule"
    appointment_id: str
    new_slot: _Slot | None
    expires_at: datetime


# A doctor's own price for a service (D17): Dr. Nair at Riverside charges above the "from" price.
PRICE_OVERRIDES = {("svc-cardiology", "doc-cardiology-1"): "1200.00"}

POLICIES = {
    "cancellation": "Cancellation is free. An appointment that has started cannot be cancelled.",
    "reschedule": "An appointment can be moved up to 2 times, at least 2 hours before it starts.",
}
MAX_RESCHEDULES = 2
RESCHEDULE_CUTOFF = timedelta(hours=2)


def _specialty_spelling(value: str) -> str:
    """ "neurologist" is the "Neurology" specialty (the real catalog does the same, catalog.py)."""
    return re.sub(r"ologists?\b", "ology", value)


def local_label(start_utc: datetime) -> str:
    """Full date, weekday and branch timezone: the overnight shift crosses midnight."""
    local = start_utc.astimezone(BRANCH_TZ)
    return f"{local:%A} {local.day} {local:%B} {local.year}, {local:%H:%M} IST"


class StubBackend(HandoffDesk):
    def __init__(self, clock: Clock, *, waitlist_enabled: bool = True):
        self._init_desk()
        self._clock = clock
        # The full plan has a waitlist; the 4-week fast track defers it (plan 14.1).
        self.waitlist_enabled = waitlist_enabled
        self.waitlist: list[dict[str, str]] = []
        self.sms_consent: set[str] = {"account-a", "account-b"}
        # The fake SMS provider: a template and IDs only, never a phone number or message text.
        self.sms_outbox: list[dict[str, str]] = []
        self._preferences: dict[str, dict[str, str]] = {}
        self._expired: dict[str, _Hold] = {}  # kept so "Hold again" can recheck the same time
        self._full: set[tuple[str, str, str]] = set()  # (branch, service, ISO date) fully booked
        self._slots: dict[str, _Slot] = {}
        self._holds: dict[str, _Hold] = {}
        self._requests: dict[str, _Request] = {}
        self._appointments: dict[str, _Appointment] = {}
        self._listed: dict[str, set[str]] = {}  # session id -> appointment ids it was shown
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
        wanted = _specialty_spelling((specialty or query).lower())
        typed = _specialty_spelling(query.lower())
        found = [
            {"service_id": f"svc-{slug}", "name": f"{name} consultation", "specialty": name}
            for slug, name, *_ in SPECIALTIES
            if wanted in name.lower() or wanted in slug or typed in name.lower()
        ]
        return {"services": found}

    def get_service_details(self, session: Session, service_id: str, doctor_id: str | None = None):
        # The real backend's shape (backend/app/catalog.py): price is a decimal string and
        # price_kind says whether it is the service's "from" price or a doctor's own price.
        service = self._service(service_id)
        price = f"{service['price_inr']}.00"
        kind = "from"
        if doctor_id is not None:
            self._doctor(doctor_id)  # an unknown doctor is a backend refusal
            if (service_id, doctor_id) in PRICE_OVERRIDES:
                price, kind = PRICE_OVERRIDES[(service_id, doctor_id)], "doctor"
        return {
            "service_id": service_id,
            "name": service["name"],
            "specialty": service["name"].removesuffix(" consultation"),
            "appointment_type": "consultation",
            "duration_min": service["duration_minutes"],
            "prep_instructions": "",
            "price": price,
            "price_kind": kind,
            "currency": "INR",
            "doctor_id": doctor_id,
        }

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
        return {
            "key": key,
            "title": f"{key.capitalize()} policy",
            "body": POLICIES[key],
            "value": None,
            "version": 1,
        }

    def get_branch_info(self, session: Session, branch_id: str):
        if branch_id not in BRANCHES:
            raise BackendError("unknown_branch")
        return {
            "branch_id": branch_id,
            "name": BRANCHES[branch_id],
            "address": f"1 Seed Road, {BRANCHES[branch_id].split()[0]}",
            "phone": BRANCH_PHONE,
            "emergency_contact": BRANCH_PHONE,
            "timezone": "Asia/Kolkata",
            "staffed_hours": {"days": "daily", "from": "08:00", "to": "20:00"},
        }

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
        if doctor_id is None:
            doctor_id = self._doctor_id(branch_id, slug)
        elif doctor_id != self._doctor_id(branch_id, slug):  # unknown, or not this branch's
            raise BackendError("unknown_doctor")
        try:
            first, last = date.fromisoformat(date_from), date.fromisoformat(date_to)
        except ValueError:
            raise BackendError("invalid_date") from None
        if last < first or (last - first).days >= MAX_RANGE_DAYS:
            raise BackendError("invalid_date_range")
        keep = TIME_OF_DAY.get(time_of_day or "", lambda t: True)
        now = self.now()
        covered = any(keep(at) for at, _ in self._shift_times(slug))
        slots = []
        day = first
        while day <= last and len(slots) < MAX_SLOTS and covered:
            if (branch_id, service_id, day.isoformat()) not in self._full:
                for start in self._starts(slug, day):
                    local = start.astimezone(BRANCH_TZ).time()
                    if start <= now or not keep(local) or len(slots) >= MAX_SLOTS:
                        continue
                    if self._taken(doctor_id, start):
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
                        {
                            "slot_token": token,
                            "doctor_id": doctor_id,
                            "local_label": local_label(start),
                        }
                    )
            day += timedelta(days=1)
        if slots:
            return {"slots": slots}
        return self._nothing_found(slug, covered)

    def mark_fully_booked(self, branch_id: str, service_id: str, day: str) -> None:
        """A test hook: every time that day at that branch and service is taken."""
        self._full.add((branch_id, service_id, day))

    def set_preference(self, account_id: str, key: str, value: str) -> None:
        """Host-side memory write (plan 8.7): one server step, never a specialist."""
        self._preferences.setdefault(account_id, {})[key] = value

    def preferences(self, session: Session) -> dict[str, str]:
        return dict(self._preferences.get(session.account_id, {})) if session.authenticated else {}

    def forget_preference(self, session: Session, key: str) -> None:
        """The patient deletes one saved fact (plan 8.7)."""
        self._require_verified(session)
        self._preferences.get(session.account_id, {}).pop(key, None)

    def forget_all_preferences(self, session: Session) -> None:
        self._require_verified(session)
        self._preferences.pop(session.account_id, None)

    def set_turn_branch(self, session: Session, branch_id: str) -> None:
        """The stub has one phone for every branch, so there is nothing to remember."""

    def branch_phones(self, session: Session) -> str:
        return BRANCH_PHONE

    def private_terms(self, session: Session) -> list[tuple[str, str]]:
        """Real names and the phone of the signed-in account, each with the neutral text that
        replaces it in anything a model reads. Profile names become their labels."""
        record = PRIVATE.get(session.account_id) if session.authenticated else None
        if record is None:
            return []
        labels = {p["profile_id"]: p["label"] for p in PROFILES}
        terms = [(record["account_name"], "[name]"), (record["phone"], "[phone]")]
        terms += [(name, labels[pid]) for pid, name in record["profiles"].items()]
        return terms

    def _nothing_found(self, slug: str, covered: bool) -> dict[str, Any]:
        """Server-authored reasons and the next steps on offer (plan 8.3). The agent relays them."""
        if not covered:
            name = next(s[1] for s in SPECIALTIES if s[0] == slug)
            return {
                "slots": [],
                "reason": "no_cover_at_requested_time",
                "message": f"{name} has no doctors at that hour.",
                "offers": ["other_times", "handoff"],
            }
        offers = ["waitlist", "other_days"] if self.waitlist_enabled else ["other_days", "handoff"]
        return {
            "slots": [],
            "reason": "none_available",
            "message": "There are no open times in that window.",
            "offers": offers,
        }

    @staticmethod
    def _shift_times(slug: str) -> list[tuple[time, int]]:
        day = [(at, 0) for at in SLOT_TIMES]
        return day + NIGHT_TIMES if slug in OVERNIGHT_SPECIALTIES else day

    def _starts(self, slug: str, day: date) -> list[datetime]:
        starts = [
            datetime.combine(day + timedelta(days=extra), at, tzinfo=BRANCH_TZ).astimezone(UTC)
            for at, extra in self._shift_times(slug)
        ]
        return sorted(starts)

    def _taken(self, doctor_id: str, start: datetime) -> bool:
        """A time with a live hold or a confirmed appointment for that doctor."""
        return any(
            h.slot.doctor_id == doctor_id and h.slot.start_utc == start
            for h in self._holds.values()
        ) or any(
            a.doctor_id == doctor_id and a.start_utc == start and a.status == "confirmed"
            for a in self._appointments.values()
        )

    # ----------------------------------------------------------------- writes

    def hold_slot(self, session: Session, slot_token: str, profile_id: str):
        self._require_verified(session)
        slot = self._slot_for(session, slot_token)
        if profile_id not in {p["profile_id"] for p in PROFILES}:
            raise BackendError("unknown_profile")
        self._expire_holds()
        if self._pending_for(session.account_id):
            raise BackendError("pending_action_exists")
        if self._taken(slot.doctor_id, slot.start_utc):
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

    def join_waitlist(
        self, session: Session, branch_id: str, service_id: str, date_from: str, date_to: str
    ):
        self._require_verified(session)
        if not self.waitlist_enabled:
            raise BackendError("waitlist_not_available")
        if branch_id not in BRANCHES:
            raise BackendError("unknown_branch")
        self._service(service_id)
        entry = {
            "account_id": session.account_id,
            "branch_id": branch_id,
            "service_id": service_id,
            "date_from": date_from,
            "date_to": date_to,
        }
        self.waitlist.append(entry)
        return {"waitlist_id": self._next("wait"), "status": "waiting"}

    def request_cancel(self, session: Session, appointment_id: str):
        self._require_verified(session)
        self._require_listed(session, appointment_id)
        appointment = self._owned(session, appointment_id)
        if appointment.status != "confirmed":
            raise BackendError("appointment_not_active")
        if appointment.start_utc <= self.now():
            raise BackendError("appointment_started")
        return self._stage(session, "cancellation", appointment_id, None)

    def request_reschedule(self, session: Session, appointment_id: str, slot_token: str):
        self._require_verified(session)
        self._require_listed(session, appointment_id)
        appointment = self._owned(session, appointment_id)
        slot = self._slot_for(session, slot_token)
        if appointment.status != "confirmed":
            raise BackendError("appointment_not_active")
        if slot.service_id != appointment.service_id:
            raise BackendError("slot_service_mismatch")
        if appointment.reschedule_count >= MAX_RESCHEDULES:
            raise BackendError("reschedule_limit_reached")
        if appointment.start_utc - self.now() < RESCHEDULE_CUTOFF:
            raise BackendError("too_late_to_reschedule")
        return self._stage(session, "reschedule", appointment_id, slot)

    # ------------------------- host-only: the Confirm button's side, never an agent tool

    def confirm_booking(self, session: Session, hold_id: str) -> dict[str, Any]:
        """Apply the booking. An expired hold never rebooks: the patient gets a message (D11)."""
        self._expire_holds()
        hold = self._holds.get(hold_id)
        if hold is None:
            lapsed = self._expired.get(hold_id)
            if lapsed is None or lapsed.account_id != session.account_id:
                raise BackendError("unknown_hold")
            return {
                "status": "expired",
                "message": (
                    f"Your hold on {self._describe(lapsed.slot)['doctor_name']} for "
                    f"{local_label(lapsed.slot.start_utc)} has expired, so nothing was booked."
                ),
                "actions": ["hold_again"],
                "hold_id": hold_id,
            }
        if hold.account_id != session.account_id:
            raise BackendError("unknown_hold")
        del self._holds[hold_id]
        slot = hold.slot
        appointment_id = self._next("appt")
        self._appointments[appointment_id] = _Appointment(
            hold.account_id,
            slot.doctor_id,
            slot.service_id,
            slot.branch_id,
            slot.start_utc,
            profile_id=hold.profile_id,
        )
        if hold.account_id in self.sms_consent:
            self.sms_outbox.append(
                {
                    "account_id": hold.account_id,
                    "template": "booking_confirmed",
                    "appointment_id": appointment_id,
                }
            )
        return {
            "appointment_id": appointment_id,
            "status": "confirmed",
            "doctor_name": self._doctor(slot.doctor_id)["name"],
            "local_label": local_label(slot.start_utc),
        }

    def confirm_request(self, session: Session, request_id: str) -> dict[str, Any]:
        """Apply a staged cancel or reschedule. Only the Confirm button reaches this (plan 9.1).

        An expired request changes nothing. A move re-checks that the new time is still free;
        the old time is released by the same step (plan 9.3).
        """
        request = self._requests.get(request_id)
        if request is None or request.account_id != session.account_id:
            raise BackendError("unknown_request")
        if request.expires_at <= self.now():
            del self._requests[request_id]
            return {
                "status": "expired",
                "message": "That request has expired, so nothing was changed.",
            }
        appointment = self._appointments[request.appointment_id]
        if appointment.status != "confirmed":
            del self._requests[request_id]
            return {
                "status": "appointment_changed",
                "message": "That appointment has already changed, so nothing was done.",
            }
        too_late = (
            appointment.start_utc <= self.now()
            if request.kind == "cancellation"
            else appointment.start_utc - self.now() < RESCHEDULE_CUTOFF
            or appointment.reschedule_count >= MAX_RESCHEDULES
        )
        if too_late:
            del self._requests[request_id]
            return {
                "status": "appointment_changed",
                "message": "That appointment can no longer be changed, so nothing was done.",
            }
        old_label = local_label(appointment.start_utc)
        template = "appointment_cancelled"
        if request.kind == "reschedule":
            slot = request.new_slot
            if (
                slot is None
                or slot.start_utc <= self.now()
                or self._taken(slot.doctor_id, slot.start_utc)
            ):
                del self._requests[request_id]
                return {
                    "status": "slot_taken",
                    "message": "Sorry, that new time has been taken, so nothing was changed.",
                }
            appointment.doctor_id = slot.doctor_id
            appointment.branch_id = slot.branch_id
            appointment.start_utc = slot.start_utc
            appointment.reschedule_count += 1
            template = "appointment_rescheduled"
        else:
            appointment.status = "cancelled"
        del self._requests[request_id]
        if request.account_id in self.sms_consent:
            self.sms_outbox.append(
                {
                    "account_id": request.account_id,
                    "template": template,
                    "appointment_id": request.appointment_id,
                }
            )
        view = self._appointment_view(request.appointment_id, appointment)
        return {
            "status": "confirmed",
            "kind": request.kind,
            "doctor_name": view["doctor_name"],
            "old_local_label": old_label,
            "local_label": view["local_label"],
        }

    def hold_again(self, session: Session, hold_id: str) -> dict[str, Any]:
        """The "Hold again" button: the same time if it is still open, never a different one.

        Lock order in the real backend: account, then doctor, then the pending row.
        """
        self._expire_holds()
        lapsed = self._expired.get(hold_id)
        if lapsed is None or lapsed.account_id != session.account_id:
            raise BackendError("unknown_hold")
        if self._pending_for(session.account_id):
            raise BackendError("pending_action_exists")
        slot = lapsed.slot
        if slot.start_utc <= self.now() or self._taken(slot.doctor_id, slot.start_utc):
            return {
                "status": "slot_taken",
                "message": (
                    f"Sorry, {local_label(slot.start_utc)} with "
                    f"{self._doctor(slot.doctor_id)['name']} has been taken."
                ),
            }
        del self._expired[hold_id]
        new_id = self._next("hold")
        self._holds[new_id] = _Hold(session.account_id, slot, lapsed.profile_id,
                                    self.now() + HOLD_TTL)  # fmt: skip
        return {"hold_id": new_id, "status": "held"}

    # ------------------------------------------- server-side state the runtime may read

    def pending_action(self, session: Session) -> dict[str, str] | None:
        """The account's one pending hold or staged request, if any (plan 8.5 gates 4, 17)."""
        self._expire_holds()
        return self._pending_for(session.account_id)

    def has_upcoming_appointment(self, session: Session) -> bool:
        return session.authenticated and any(
            a.account_id == session.account_id
            and a.status == "confirmed"
            and a.start_utc > self.now()
            for a in self._appointments.values()
        )

    def changes_made(self, session: Session) -> set[str]:
        """The kinds of change already applied to the account's appointments still ahead."""
        ahead = [
            a
            for a in self._appointments.values()
            if session.authenticated
            and a.account_id == session.account_id
            and a.start_utc > self.now()
        ]
        made = {"cancellation"} if any(a.status == "cancelled" for a in ahead) else set()
        if any(a.reschedule_count for a in ahead):
            made.add("reschedule")
        return made

    def reschedule_count(self, appointment_id: str) -> int:
        return self._appointments[appointment_id].reschedule_count

    def appointment_profile(self, appointment_id: str) -> str | None:
        return self._appointments[appointment_id].profile_id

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
        name = PRIVATE.get(hold.account_id, {}).get("profiles", {}).get(hold.profile_id)
        card = self._describe(hold.slot) | {"hold_id": hold_id}
        return card | {"profile_name": name} if name else card  # the UI shows the real name

    def describe_request(self, session: Session, request_id: str) -> dict[str, str] | None:
        """A staged cancel or reschedule for its confirm card: the appointment, and for a
        reschedule the new time. Doctor, service and times only (plan 8.4)."""
        request = self._requests.get(request_id)
        if request is None or request.account_id != session.account_id:
            return None
        appointment = self._appointments[request.appointment_id]
        view = self._appointment_view(request.appointment_id, appointment)
        card = {
            "request_id": request_id,
            "kind": request.kind,
            "appointment_id": request.appointment_id,
            "doctor_name": view["doctor_name"],
            "service_name": view["service_name"],
            "local_label": view["local_label"],
        }
        if request.new_slot is not None:
            card["new_local_label"] = local_label(request.new_slot.start_utc)
        return card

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
            self._expired[hold_id] = self._holds.pop(hold_id)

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
