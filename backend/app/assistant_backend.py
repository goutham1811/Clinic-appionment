"""The real backend behind the assistant library (issue #109).

The assistant library calls a ``ClinicBackend`` as ``method(session, **args)``. This class is
that backend, built on the clinic's own modules, so the business rules (availability, holds,
consent, handoffs) stay in the backend and nowhere else (plan principle 7).

Library ids are strings; the database's are integers, converted here. Identity is the server
session's: no method takes a patient. Nothing here logs a message, a name or a phone number.

Booking agent only (issue #109). Reschedule, cancel, waitlist and "Resume booking" after an
urgent message are not wired; see the follow-ups in the pull request.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from assistant.stub_backend import BackendError
from sqlalchemy import text
from sqlalchemy.engine import Engine

from app import anonymous_urgent, availability, bookings, catalog, handoffs, profiles
from app.availability import OpenSlot, TimeWindow
from app.clock import Clock
from app.config import Settings
from app.metrics import Metrics
from app.notifications.sms import SmsProvider
from app.slot_tokens import InvalidSlotToken

MAX_OFFERED_SLOTS = 5000  # offered-slot memory across sessions; oldest offers are forgotten first

MAX_RANGE_DAYS = 7  # the assistant asks for a few days at a time


def _int(value: Any, code: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise BackendError(code) from None


def _plain(value: Any) -> Any:
    """JSON-safe data for a model: ids become strings, money becomes text."""
    if isinstance(value, dict):
        return {
            key: str(item) if key == "id" or key.endswith("_id") else _plain(item)
            for key, item in value.items()
            if item is not None
        }
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    return value


def _renamed(row: dict[str, Any], **names: str) -> dict[str, Any]:
    """``id`` becomes ``service_id``, and so on, so the model sees one kind of id per field."""
    return _plain({names.get(key, key): value for key, value in row.items()})


class RealBackend:
    """One per app. Per-session state is only the offered slots, which are signed tokens
    anyway; losing them (a restart) only means the patient asks for times again."""

    waitlist_enabled = False  # the waitlist is not wired to the assistant yet

    def __init__(
        self, engine: Engine, settings: Settings, clock: Clock, sms: SmsProvider, metrics: Metrics
    ):
        self._engine, self._settings, self._clock = engine, settings, clock
        self._sms, self._metrics = sms, metrics
        self._offered: OrderedDict[tuple[str, str], tuple[OpenSlot, int, int]] = OrderedDict()
        self._turn_branch: dict[str, str] = {}
        self._turn_urgent_counted: set[str] = set()

    def set_turn_branch(self, session: Any, branch_id: int | str) -> None:
        """The branch in effect in the chat; a handoff the model opens defaults to it."""
        self._turn_branch[str(session.session_id)] = str(branch_id)

    def end_turn(self, session: Any) -> None:
        self._turn_branch.pop(str(session.session_id), None)
        self._turn_urgent_counted.discard(str(session.session_id))

    def now(self) -> datetime:
        return self._clock.now()

    # ------------------------------------------------------------------ identity

    @staticmethod
    def _account(session: Any) -> int:
        if not session.authenticated:
            raise BackendError("unauthenticated")
        return int(session.account_id)

    def private_terms(self, session: Any) -> list[tuple[str, str]]:
        """Names and the phone of the signed-in account, each with the neutral text that
        replaces it in anything a model reads. Profile names become their labels."""
        if not session.authenticated:
            return []
        account_id = int(session.account_id)
        terms: list[tuple[str, str]] = []
        with self._engine.connect() as conn:
            row = conn.execute(
                text("SELECT phone FROM patient_accounts WHERE id = :a"), {"a": account_id}
            ).one_or_none()
            if row is not None and row.phone:
                terms.append((row.phone, "[phone]"))
            for profile in profiles.list_profiles(conn, account_id, self.now()):
                name = conn.execute(
                    text("SELECT name FROM patient_profiles WHERE id = :p"),
                    {"p": profile.id},
                ).scalar_one_or_none()
                if name:
                    terms.append((name, profile.label))
        return terms

    def preferences(self, session: Any) -> dict[str, str]:
        return {}  # saved preferences (plan 8.7) are not wired yet

    def set_preference(self, account_id: str, key: str, value: str) -> None:
        return None

    # ------------------------------------------------------------------ reads

    def list_branches(self, session: Any) -> dict[str, Any]:
        with self._engine.connect() as conn:
            rows = catalog.list_branches(conn)
        return {"branches": [{"branch_id": str(r["id"]), "name": r["name"]} for r in rows]}

    def search_services(self, session: Any, query: str = "", specialty: str | None = None):
        with self._engine.connect() as conn:
            rows = catalog.search_services(conn, query or None, specialty)
        return {"services": [_renamed(r, id="service_id") for r in rows]}

    def get_service_details(self, session: Any, service_id: str, doctor_id: str | None = None):
        sid = _int(service_id, "unknown_service")
        did = None if doctor_id is None else _int(doctor_id, "unknown_doctor")
        try:
            with self._engine.connect() as conn:
                return _renamed(catalog.get_service_details(conn, sid, did), id="service_id")
        except catalog.NotFoundError:
            raise BackendError("unknown_service") from None

    def search_doctors(
        self,
        session: Any,
        branch_id: str,
        specialty: str | None = None,
        service_id: str | None = None,
        name: str | None = None,
    ):
        bid = _int(branch_id, "unknown_branch")
        sid = None if service_id is None else _int(service_id, "unknown_service")
        with self._engine.connect() as conn:
            rows = catalog.search_doctors(conn, bid, specialty, sid, name)
        return {"doctors": [_renamed(r, id="doctor_id") for r in rows]}

    def get_doctor(self, session: Any, doctor_id: str):
        try:
            with self._engine.connect() as conn:
                return _renamed(
                    catalog.get_doctor(conn, _int(doctor_id, "unknown_doctor")), id="doctor_id"
                )
        except catalog.NotFoundError:
            raise BackendError("unknown_doctor") from None

    def get_policy(self, session: Any, key: str):
        try:
            with self._engine.connect() as conn:
                return _plain(catalog.get_policy(conn, key))
        except catalog.NotFoundError:
            raise BackendError("unknown_policy") from None

    def get_branch_info(self, session: Any, branch_id: str):
        try:
            with self._engine.connect() as conn:
                return _renamed(
                    catalog.get_branch_info(conn, _int(branch_id, "unknown_branch")),
                    id="branch_id",
                )
        except catalog.NotFoundError:
            raise BackendError("unknown_branch") from None

    def list_my_profiles(self, session: Any):
        account_id = self._account(session)
        with self._engine.connect() as conn:
            found = profiles.list_profiles(conn, account_id, self.now())
        return {"profiles": [{"profile_id": str(p.id), "label": p.label} for p in found]}

    def get_availability(
        self,
        session: Any,
        branch_id: str,
        service_id: str,
        date_from: str,
        date_to: str,
        doctor_id: str | None = None,
        time_of_day: str | None = None,
    ):
        self._account(session)
        bid, sid = _int(branch_id, "unknown_branch"), _int(service_id, "unknown_service")
        did = None if doctor_id is None else _int(doctor_id, "unknown_doctor")
        try:
            first, last = date.fromisoformat(date_from), date.fromisoformat(date_to)
        except ValueError:
            raise BackendError("invalid_date") from None
        if last < first or (last - first).days >= MAX_RANGE_DAYS:
            raise BackendError("invalid_date_range")
        window = None
        if time_of_day:
            if time_of_day not in availability.TIME_OF_DAY:
                raise BackendError("invalid_time_of_day")
            window = TimeWindow(*availability.TIME_OF_DAY[time_of_day])
        try:
            with self._engine.connect() as conn:
                result = availability.get_availability(
                    conn,
                    secret=self._settings.slot_token_secret,
                    session_id=str(session.session_id),
                    now=self.now(),
                    branch_id=bid,
                    service_id=sid,
                    date_from=first,
                    date_to=last,
                    doctor_id=did,
                    window=window,
                    limit=6,
                )
        except catalog.NotFoundError:
            raise BackendError("not_found") from None
        if result.slots:
            for slot in result.slots:
                self._offered[(str(session.session_id), slot.slot_token)] = (slot, bid, sid)
            while len(self._offered) > MAX_OFFERED_SLOTS:
                self._offered.popitem(last=False)
            return {
                "slots": [
                    {
                        "slot_token": s.slot_token,
                        "doctor_id": str(s.doctor_id),
                        "local_label": s.label,
                    }
                    for s in result.slots
                ]
            }
        coverage = result.coverage
        return {
            "slots": [],
            "reason": coverage.reason or "none_available",
            "message": coverage.message or "There are no open times in that window.",
            "offers": ["other_times", "handoff"]
            if coverage.reason == "no_cover_at_requested_time"
            else ["other_days", "handoff"],
        }

    # ------------------------------------------------------------------ holds

    def hold_slot(self, session: Any, slot_token: str, profile_id: str):
        account_id = self._account(session)
        pid = _int(profile_id, "unknown_profile")
        try:
            pending = bookings.hold_slot(
                self._engine,
                secret=self._settings.slot_token_secret,
                session_id=int(session.session_id),
                account_id=account_id,
                slot_token=slot_token,
                profile_id=pid,
                now=self.now(),
            )
        except InvalidSlotToken:
            raise BackendError("invalid_slot_token") from None
        except profiles.ProfileNotFound:
            raise BackendError("unknown_profile") from None
        except profiles.GuardianConsentRequired:
            raise BackendError("guardian_consent_required") from None
        except bookings.PendingActionExists:
            raise BackendError("pending_action_exists") from None
        except bookings.SlotUnavailable:
            raise BackendError("slot_taken") from None
        left = (pending.expires_at - self.now()).total_seconds()
        return {
            "hold_id": str(pending.id),
            "status": "held",
            "hold_minutes": max(1, math.ceil(left / 60)),
        }

    def release_hold(self, session: Any, hold_id: str):
        account_id = self._account(session)
        try:
            bookings.release_hold(
                self._engine,
                account_id=account_id,
                hold_id=_int(hold_id, "unknown_hold"),
                now=self.now(),
            )
        except bookings.PendingActionNotFound:
            raise BackendError("unknown_hold") from None
        return {"hold_id": hold_id, "status": "released"}

    def _pending(self, account_id: int) -> bookings.PendingAction | None:
        with self._engine.connect() as conn:
            return bookings.current_pending_action(conn, account_id, self.now())

    def pending_action(self, session: Any) -> dict[str, str] | None:
        if not session.authenticated:
            return None
        pending = self._pending(int(session.account_id))
        if pending is None:
            return None
        return {
            "type": "booking" if pending.type == "booking" else pending.type,
            "id": str(pending.id),
        }

    def has_upcoming_appointment(self, session: Any) -> bool:
        if not session.authenticated:
            return False
        with self._engine.connect() as conn:
            return conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM appointments WHERE account_id = :a "
                    "AND status = 'confirmed' AND end_at > :now)"
                ),
                {"a": int(session.account_id), "now": self.now()},
            ).scalar_one()

    def changes_made(self, session: Any) -> set[str]:
        if not session.authenticated:
            return set()
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT bool_or(status = 'cancelled') AS cancellation, "
                    "bool_or(reschedule_count > 0) AS reschedule FROM appointments "
                    "WHERE account_id = :a AND end_at > :now"
                ),
                {"a": int(session.account_id), "now": self.now()},
            ).one()
        return {kind for kind, made in row._mapping.items() if made}

    # Joins for the presentation tools. They never reach the model.

    def describe_slot(self, session: Any, slot_token: str) -> dict[str, str] | None:
        offered = self._offered.get((str(session.session_id), slot_token))
        if offered is None:
            return None
        slot, branch_id, service_id = offered
        with self._engine.connect() as conn:
            names = conn.execute(
                text(
                    "SELECT b.name AS branch, s.name AS service FROM branches b, services s "
                    "WHERE b.id = :b AND s.id = :s"
                ),
                {"b": branch_id, "s": service_id},
            ).one()
        return {
            "doctor_name": slot.doctor_name,
            "service_name": names.service,
            "branch_name": names.branch,
            "local_label": slot.label,
            "slot_token": slot_token,
        }

    def describe_hold(self, session: Any, hold_id: str) -> dict[str, str] | None:
        if not session.authenticated:
            return None
        pending = self._pending(int(session.account_id))
        if pending is None or str(pending.id) != str(hold_id):
            return None
        with self._engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT b.name AS branch, p.name AS patient FROM branches b, "
                    "patient_profiles p WHERE b.id = :b AND p.id = :p"
                ),
                {"b": pending.branch_id, "p": pending.profile_id},
            ).one()
        return {
            "doctor_name": pending.doctor_name,
            "service_name": pending.service_name,
            "branch_name": row.branch,
            "local_label": pending.label,
            "hold_id": str(pending.id),
            "profile_label": pending.profile_label,
            "profile_name": row.patient,  # the card shows the real name; the model never does
        }

    def describe_request(self, session: Any, request_id: str) -> dict[str, str] | None:
        """A staged cancel or reschedule for its confirm card: doctor, service and time only."""
        if not session.authenticated:
            return None
        pending = self._pending(int(session.account_id))
        if pending is None or pending.type == "booking" or str(pending.id) != str(request_id):
            return None
        return {
            "request_id": str(pending.id),
            "kind": pending.type,
            "appointment_id": str(pending.appointment_id),
            "doctor_name": pending.doctor_name,
            "service_name": pending.service_name,
            "local_label": pending.label,
            "profile_label": pending.profile_label,
        }

    # ------------------------------------------------------------------ handoff

    def open_handoff(self, session: Any) -> str | None:
        if not session.authenticated:
            return None
        view = handoffs.current_handoff(
            self._engine, self._settings, int(session.account_id), self.now()
        )
        return None if view["handoff"] is None else str(view["handoff"]["id"])

    def branch_phones(self, session: Any) -> str:
        """The phone of the branch the patient is on (all of them if none): a read, no ticket."""
        branch_id = self._turn_branch.get(str(session.session_id))
        bid = None if branch_id is None else _int(branch_id, "unknown_branch")
        return ", ".join(b["phone"] for b in handoffs.anonymous_branches(self._engine, bid))

    def create_handoff(
        self,
        session: Any,
        reason_code: str,
        summary: str,
        priority: str | None = None,
        source_agent: str = "orchestrator",
        branch_id: str | None = None,
    ) -> dict[str, Any]:
        urgent = priority == "urgent" or reason_code == "urgent"
        branch_id = branch_id or self._turn_branch.get(str(session.session_id))
        bid = None if branch_id is None else _int(branch_id, "unknown_branch")
        if not session.authenticated:
            branches = handoffs.anonymous_branches(self._engine, bid)
            phones = ", ".join(b["phone"] for b in branches)
            if urgent:  # the urgent card never offers OTP (D53)
                if str(session.session_id) not in self._turn_urgent_counted:
                    self._turn_urgent_counted.add(str(session.session_id))
                    self.count_anonymous_urgent(branch_id, "model")
                return {"status": "anonymous", "branch_phone": phones}
            return {"status": "anonymous", "branch_phone": phones, "offer": "verify_by_otp"}
        if reason_code not in handoffs.REASON_CODES:
            raise BackendError("invalid_reason_code")
        if source_agent not in handoffs.SOURCE_AGENTS:
            raise BackendError("invalid_source_agent")
        account_id = int(session.account_id)
        try:
            if urgent:
                done = handoffs.escalate_urgent(
                    self._engine,
                    self._sms,
                    self._metrics,
                    account_id,
                    self.now(),
                    branch_id=bid,
                    reason_code=reason_code,
                    source_agent=source_agent,
                    summary=summary or handoffs.URGENT_SUMMARY,
                    update_summary=True,
                )
                return self._open_result(done.handoff, done.created, done.desk, done.emergency)
            made = handoffs.create_handoff(
                self._engine,
                account_id,
                self.now(),
                branch_id=bid,
                reason_code=reason_code,
                source_agent=source_agent,
                summary=summary or None,
                priority="normal",
            )
        except handoffs.BranchRequired:
            raise BackendError("branch_required") from None
        except handoffs.BranchNotFound:
            raise BackendError("unknown_branch") from None
        return self._open_result(made.handoff, made.created, made.desk, None)

    @staticmethod
    def _open_result(
        handoff: dict[str, Any], created: bool, desk: dict[str, Any], emergency: Any
    ) -> dict[str, Any]:
        result = {
            "status": "open",
            "handoff_id": str(handoff["id"]),
            "created": created,
            "priority": handoff["priority"],
            "reason_code": handoff["reason_code"],
            "source_agent": handoff["source_agent"],
            "desk": desk,
        }
        if emergency is not None:
            result["emergency"] = emergency
        return result

    def escalate_urgent(
        self, session: Any, message: str, branch_id: str | None = None
    ) -> dict[str, Any]:
        """A verified patient's urgent message: one ticket, raised in place, the message in its
        thread, one alert. The emergency card comes back every time (D52)."""
        bid = None if branch_id is None else _int(branch_id, "unknown_branch")
        try:
            done = handoffs.escalate_urgent(
                self._engine,
                self._sms,
                self._metrics,
                self._account(session),
                self.now(),
                branch_id=bid,
                message=message,
            )
        except handoffs.BranchRequired:
            raise BackendError("branch_required") from None
        except handoffs.BranchNotFound:
            raise BackendError("unknown_branch") from None
        return self._open_result(done.handoff, done.created, done.desk, done.emergency)

    def never_mind(self, session: Any) -> bool:
        if not session.authenticated:
            return False
        try:
            handoffs.never_mind(self._engine, int(session.account_id), self.now())
        except handoffs.NoOpenHandoff:
            return False
        return True

    def post_patient_message(self, session: Any, text_: str) -> None:
        try:
            handoffs.post_patient_message(self._engine, self._account(session), self.now(), text_)
        except handoffs.NoOpenHandoff:
            return None

    def handoff_status(self, session: Any) -> dict[str, Any] | None:
        if not session.authenticated:
            return None
        account_id = int(session.account_id)
        view = handoffs.current_handoff(self._engine, self._settings, account_id, self.now())
        if view["handoff"] is None:
            return None
        thread = handoffs.patient_messages(self._engine, account_id)
        return {
            "handoff_id": str(view["handoff"]["id"]),
            "priority": view["handoff"]["priority"],
            "staff_replies": [m["body"] for m in thread if m["sender"] == "staff"],
            "desk": view["desk"],
            "fallback": view["fallback"],
        }

    def release_for_urgent(self, session: Any) -> dict[str, Any] | None:
        """Release the account's hold at once (D43). There is no "Resume booking" yet, so no
        resume token comes back and the chat shows no button."""
        pending = self._pending(self._account(session))
        if pending is not None and pending.type == "booking":
            bookings.release_hold(
                self._engine,
                account_id=int(session.account_id),
                hold_id=pending.id,
                now=self.now(),
            )
        return None

    def resume_after_urgent(self, session: Any, token: str) -> dict[str, Any]:
        raise BackendError("resume_unavailable")

    def count_anonymous_urgent(self, branch_id: str | None, stage: str) -> None:
        """Content-free: a metric and a stored count per branch, day and stage. No text, no
        address, no session. A failed write is logged, never raised."""
        self._metrics.inc("assistant_anonymous_urgent")
        anonymous_urgent.record(self._engine, branch_id, stage, self.now())
