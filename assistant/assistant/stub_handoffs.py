"""The stub's handoff desk and urgent flow: a small model of ``backend/app/handoffs.py``.

The real rules live only in the clinic backend. This mirrors the ones the assistant leans on,
so the turn seam can be tested without a database: one open ticket per account, escalated in
place; the desk's staffed hours and the 15-minute fallback; one content-free alert per
escalation; the urgent release of a hold with a resume window; and the anonymous-urgent
counter. Identity comes from the session. Nothing here is an agent tool except ``create_handoff``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .runtime import Session

REASON_CODES = frozenset(
    {
        "not_in_data",
        "patient_request",
        "complaint",
        "repeated_failure",
        "urgent",
        "distress",
        "agent_error",
    }
)
SOURCE_AGENTS = frozenset({"orchestrator", "booking", "reschedule", "cancellation", "faq"})
DESK_OPENS = time(8, 0)  # staffed hours, branch time (plan A11 is provisional)
DESK_CLOSES = time(20, 0)
FALLBACK_AFTER = timedelta(minutes=15)  # D4
EMERGENCY_LINE = "112 or 108"
EMERGENCY_CONTACTS = {"branch-1": "+91 00000 00101", "branch-2": "+91 00000 00102"}
ALL_BRANCHES = "all"  # an unknown branch alerts every branch, never a guessed one (D53)
URGENT_SUMMARY = "Urgent message from the patient. See the thread."
CLOSED_BY = ("staff", "patient", "system")


@dataclass
class _Ticket:
    id: str
    account_id: str
    branch_id: str | None  # None when the patient's branch is not known
    reason_code: str
    source_agent: str
    summary: str
    priority: str
    opened_at: datetime
    queued_for: datetime | None
    status: str = "open"
    first_response_at: datetime | None = None
    urgent_escalated: bool = False
    acknowledged: bool = False
    thread: list[dict[str, str]] = field(default_factory=list)  # sender, body
    closed_by: str | None = None


@dataclass
class _Released:
    """A pending action released by an urgent message. Its contents live 10 minutes (D51)."""

    account_id: str
    kind: str  # booking, reschedule or cancellation
    expires_at: datetime
    slot: Any = None
    profile_id: str | None = None
    appointment_id: str | None = None


class HandoffDesk:
    """Mixed into ``StubBackend``. Needs ``now``, ``_next``, ``_holds``, ``_requests``,
    ``_expire_holds``, ``_taken``, ``_describe``, ``_stage_for``-style helpers from it."""

    def _init_desk(self) -> None:
        self._handoffs: dict[str, str] = {}  # account id -> its one open ticket id
        self._tickets: dict[str, _Ticket] = {}
        self._released: dict[str, _Released] = {}  # resume token -> what urgent released
        self.audit_log: list[dict[str, str]] = []  # ids and reasons only, never message text
        self.urgent_alerts: list[dict[str, str]] = []  # branch and ticket ids, never any text
        self._anonymous_urgent: dict[tuple[str, str, str], int] = {}

    # ------------------------------------------------------------ the desk

    @staticmethod
    def _local(value: datetime) -> datetime:
        from .stub_backend import BRANCH_TZ

        return value.astimezone(BRANCH_TZ)

    def desk_status(self, now: datetime | None = None) -> dict[str, Any]:
        """Staffed: say who will reply. Closed: name the next opening (full date) and the phone."""
        from .stub_backend import BRANCH_PHONE, BRANCH_TZ, local_label

        now = now or self.now()
        local = self._local(now)
        if DESK_OPENS <= local.time() < DESK_CLOSES:
            return {
                "staffed": True,
                "next_opens_at": None,
                "branch_phone": BRANCH_PHONE,
                "message": "Your request has been passed to the branch team. They will reply here.",
            }
        day: date = local.date() if local.time() < DESK_OPENS else local.date() + timedelta(days=1)
        opens = datetime.combine(day, DESK_OPENS, tzinfo=BRANCH_TZ).astimezone(UTC)
        return {
            "staffed": False,
            "next_opens_at": f"{opens:%Y-%m-%dT%H:%M:%SZ}",  # text, as the real backend sends
            "branch_phone": BRANCH_PHONE,
            "message": (
                f"Our desk is closed right now. It next opens on {local_label(opens)}. "
                f"Your request is queued. For anything urgent, call the branch on {BRANCH_PHONE}."
            ),
        }

    def create_handoff(
        self,
        session: Session,
        reason_code: str,
        summary: str,
        priority: str | None = None,
        source_agent: str = "orchestrator",
        branch_id: str | None = None,
    ) -> dict[str, Any]:
        """One open ticket per account. A repeat call updates it in place, never adds one."""
        from .stub_backend import BRANCH_PHONE, BackendError

        if not session.authenticated and reason_code == "urgent":
            # The urgent card never offers OTP (D53); the content-free counter notes it.
            self.count_anonymous_urgent(None, "model")
            return {
                "status": "anonymous",
                "branch_phone": BRANCH_PHONE,
                "emergency": self._emergency(None),
            }
        if not session.authenticated:  # no verified phone, no ticket (D13)
            return {"status": "anonymous", "branch_phone": BRANCH_PHONE, "offer": "verify_by_otp"}
        if reason_code not in REASON_CODES:
            raise BackendError("invalid_reason_code")
        if source_agent not in SOURCE_AGENTS:
            raise BackendError("invalid_source_agent")
        urgent = priority == "urgent" or reason_code == "urgent"
        ticket, created = self._open_or_update(
            session, reason_code, source_agent, summary, branch_id, urgent
        )
        return self._ticket_result(ticket, created)

    def _open_or_update(
        self,
        session: Session,
        reason_code: str,
        source_agent: str,
        summary: str,
        branch_id: str | None,
        urgent: bool,
    ) -> tuple[_Ticket, bool]:
        ticket_id = self._handoffs.get(session.account_id)
        created = ticket_id is None
        if created:
            now = self.now()
            desk = self.desk_status(now)
            ticket = _Ticket(
                self._next("handoff"),
                session.account_id,
                branch_id if branch_id in EMERGENCY_CONTACTS else None,
                reason_code,
                source_agent,
                summary,
                "urgent" if urgent else "normal",
                now,
                None if desk["staffed"] else datetime.fromisoformat(desk["next_opens_at"]),
            )
            self._tickets[ticket.id] = ticket
            self._handoffs[session.account_id] = ticket.id
        else:
            ticket = self._tickets[ticket_id]
            if not urgent and ticket.priority != "urgent":  # updated in place, like the backend
                ticket.reason_code, ticket.source_agent, ticket.summary = (
                    reason_code,
                    source_agent,
                    summary,
                )
            if urgent and ticket.priority != "urgent":
                ticket.priority = "urgent"
                ticket.reason_code = "urgent"  # raised in place (D44, D52)
        if urgent:
            self._escalate(ticket)
        return ticket, created

    def _escalate(self, ticket: _Ticket) -> bool:
        """The first escalation of a ticket sends the one alert to the branch emergency contact."""
        if ticket.urgent_escalated:
            return False
        ticket.urgent_escalated = True
        branch = ticket.branch_id or ALL_BRANCHES
        self.urgent_alerts.append({"ticket_id": ticket.id, "branch_id": branch})
        self.audit_log.append(
            {
                "action": "handoff.urgent_escalate",
                "entity_id": ticket.id,
                "branch": branch,
            }
        )
        return True

    def _ticket_result(self, ticket: _Ticket, created: bool) -> dict[str, Any]:
        result: dict[str, Any] = {
            "status": "open",
            "handoff_id": ticket.id,
            "created": created,
            "priority": ticket.priority,
            "reason_code": ticket.reason_code,
            "source_agent": ticket.source_agent,
            "desk": self.desk_status(),
        }
        if ticket.priority == "urgent":
            result["emergency"] = self._emergency(ticket.branch_id)
        return result

    @staticmethod
    def _emergency(branch_id: str | None) -> dict[str, str]:
        """The selected branch's contact; with no known branch, every branch's (D53)."""
        if branch_id in EMERGENCY_CONTACTS:
            contact = EMERGENCY_CONTACTS[branch_id]
            tail = f"the branch emergency contact on {contact}"
        else:
            contact = ", ".join(EMERGENCY_CONTACTS.values())
            tail = f"a branch emergency contact on {' or '.join(EMERGENCY_CONTACTS.values())}"
        return {
            "emergency_line": EMERGENCY_LINE,
            "branch_emergency_contact": contact,
            "message": (
                f"If this is an emergency, call {EMERGENCY_LINE} now. You can also call {tail}."
            ),
        }

    def open_handoff(self, session: Session) -> str | None:
        return self._handoffs.get(session.account_id) if session.authenticated else None

    def tickets_of(self, account_id: str) -> list[_Ticket]:
        return [t for t in self._tickets.values() if t.account_id == account_id]

    # --------------------------------------------------------- the thread

    def post_patient_message(self, session: Session, text: str) -> None:
        """While a ticket is open the patient's message goes to the staff inbox (gate 18)."""
        ticket = self._open_ticket(session)
        if ticket is not None:
            ticket.thread.append({"sender": "patient", "body": text})

    def staff_reply(self, handoff_id: str, text: str) -> None:
        ticket = self._tickets[handoff_id]
        ticket.thread.append({"sender": "staff", "body": text})
        if ticket.first_response_at is None:
            ticket.first_response_at = self.now()

    def staff_acknowledge(self, handoff_id: str) -> None:
        self._tickets[handoff_id].acknowledged = True

    def staff_close(self, handoff_id: str) -> None:
        self._close(self._tickets[handoff_id], "staff")

    def never_mind(self, session: Session) -> bool:
        """The patient closes their own ticket and the assistant resumes."""
        ticket = self._open_ticket(session)
        if ticket is None:
            return False
        self._close(ticket, "patient")
        return True

    def _close(self, ticket: _Ticket, by: str) -> None:
        ticket.status = "closed"
        ticket.closed_by = by
        self._handoffs.pop(ticket.account_id, None)

    def _open_ticket(self, session: Session) -> _Ticket | None:
        ticket_id = self.open_handoff(session)
        return self._tickets[ticket_id] if ticket_id else None

    def handoff_status(self, session: Session) -> dict[str, Any] | None:
        """What the chat shows for the account's open ticket: staff replies, the desk line and,
        after 15 unanswered minutes, the branch phone (D4). None when no ticket is open."""
        from .stub_backend import BRANCH_PHONE

        ticket = self._open_ticket(session)
        if ticket is None:
            return None
        counted_from = max(ticket.opened_at, ticket.queued_for or ticket.opened_at)
        fallback = None
        if ticket.first_response_at is None and self.now() >= counted_from + FALLBACK_AFTER:
            message = (
                f"We have not been able to reply yet. You can call the branch on {BRANCH_PHONE}."
            )
            if ticket.priority == "urgent":
                message = f"If this is an emergency, call {EMERGENCY_LINE} now. " + message
            fallback = {"branch_phone": BRANCH_PHONE, "message": message}
        return {
            "handoff_id": ticket.id,
            "priority": ticket.priority,
            "staff_replies": [m["body"] for m in ticket.thread if m["sender"] == "staff"],
            "desk": self.desk_status(),
            "fallback": fallback,
        }

    # ------------------------------------------------------- urgent flow

    def escalate_urgent(
        self, session: Session, message: str, branch_id: str | None = None
    ) -> dict[str, Any]:
        """A verified patient's urgent message: open or raise the one ticket, add the message to
        the thread, alert once. The emergency card comes back every time (D52)."""
        ticket, created = self._open_or_update(
            session, "urgent", "orchestrator", URGENT_SUMMARY, branch_id, True
        )
        ticket.thread.append({"sender": "patient", "body": message})
        return self._ticket_result(ticket, created)

    def release_for_urgent(self, session: Session) -> dict[str, Any] | None:
        """Release the account's hold at once (D43). A staged request keeps its contents for its
        normal 10 minutes so "Resume booking" can use them (D51); a released reschedule never
        touches the original appointment. Audited with reason ``urgent``."""
        from .stub_backend import HOLD_TTL, REQUEST_TTL

        self._expire_holds()
        now = self.now()
        for hold_id, hold in list(self._holds.items()):
            if hold.account_id != session.account_id:
                continue
            del self._holds[hold_id]  # the time is open to others immediately
            token = self._next("resume")
            self._released[token] = _Released(
                hold.account_id,
                "booking",
                hold.expires_at - HOLD_TTL + REQUEST_TTL,
                slot=hold.slot,
                profile_id=hold.profile_id,
            )
            return self._released_view(token, "hold.release", hold_id, now)
        for request_id, request in list(self._requests.items()):
            if request.account_id != session.account_id or request.expires_at <= now:
                continue
            del self._requests[request_id]
            token = self._next("resume")
            self._released[token] = _Released(
                request.account_id,
                request.kind,
                request.expires_at,
                slot=request.new_slot,
                appointment_id=request.appointment_id,
            )
            return self._released_view(token, "request.release", request_id, now)
        return None

    def _released_view(self, token: str, action: str, entity_id: str, now: datetime):
        released = self._released[token]
        self.audit_log.append({"action": action, "entity_id": entity_id, "reason": "urgent"})
        return {"resume_token": token, "kind": released.kind, "resume_until": released.expires_at}

    def resume_after_urgent(self, session: Session, token: str) -> dict[str, Any]:
        """The "Resume booking" button: a fresh hold if the same time is still free, else a
        message. Never an automatic rebook, and never a different time."""
        from .stub_backend import HOLD_TTL, REQUEST_TTL, BackendError, _Hold, _Request, local_label

        self._expire_holds()
        released = self._released.get(token)
        if released is None or released.account_id != session.account_id:
            raise BackendError("unknown_resume")
        now = self.now()
        if released.expires_at <= now:
            del self._released[token]
            return {
                "status": "expired",
                "message": "That request has expired, so nothing was held.",
            }
        if self._pending_for(session.account_id):
            raise BackendError("pending_action_exists")
        if released.kind != "booking" and not self._target_still_valid(session, released, now):
            del self._released[token]
            return {
                "status": "appointment_changed",
                "message": (
                    "That appointment has changed or is no longer available, so I did not "
                    f"restart the {released.kind}. Please check your appointments."
                ),
            }
        slot = released.slot
        if slot is not None and (
            slot.start_utc <= now or self._taken(slot.doctor_id, slot.start_utc)
        ):
            del self._released[token]
            return {
                "status": "slot_taken",
                "message": (
                    f"Sorry, {local_label(slot.start_utc)} has been taken. "
                    "I can show you other times."
                ),
                "actions": ["find_other_times"],
            }
        del self._released[token]
        if released.kind == "booking":
            hold_id = self._next("hold")
            self._holds[hold_id] = _Hold(
                session.account_id, slot, released.profile_id or "", now + HOLD_TTL
            )
            return {"status": "held", "kind": "booking", "hold_id": hold_id}
        request_id = self._next("req")
        self._requests[request_id] = _Request(
            session.account_id,
            released.kind,
            released.appointment_id or "",
            slot,
            now + REQUEST_TTL,
        )
        return {"status": "staged", "kind": released.kind, "request_id": request_id}

    def _target_still_valid(self, session: Session, released: _Released, now: datetime) -> bool:
        """The released cancel or reschedule's appointment must still exist, still be this
        patient's, still be confirmed and not have started."""
        appointment = self._appointments.get(released.appointment_id or "")
        return (
            appointment is not None
            and appointment.account_id == session.account_id
            and appointment.status == "confirmed"
            and appointment.start_utc > now
        )

    def count_anonymous_urgent(self, branch_id: str | None, stage: str) -> None:
        """Content-free: day, branch or "unknown", and stage. No text, IP or session id."""
        key = (self.now().date().isoformat(), branch_id or "unknown", stage)
        self._anonymous_urgent[key] = self._anonymous_urgent.get(key, 0) + 1

    def anonymous_urgent_counts(self) -> list[dict[str, Any]]:
        return [
            {"day": day, "branch": branch, "stage": stage, "count": count}
            for (day, branch, stage), count in sorted(self._anonymous_urgent.items())
        ]
