"""``POST /assistant/turn``: the assistant over HTTP (issue #109; plan A.4 RTE, GAT, PII, SAF, AHF).

The model and the urgency classifier are scripted, so no model key is needed. The backend is the
real one, on real PostgreSQL: holds, slot tokens and handoffs are the production code. Each test
builds the small clinic it needs (one branch, one doctor, one 30-minute service).
"""

import json
import logging
from datetime import date, time, timedelta
from types import SimpleNamespace

import pytest
from assistant.model import ScriptedModel, calls, say
from assistant.prescreen import ScriptedClassifier
from assistant.runtime import NOTHING_CANCELLED_REPLY, NOTHING_MOVED_REPLY
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.auth.sessions import create_session
from app.main import create_app
from app.notifications.email import FakeEmailProvider
from tests.factories import (
    make_account,
    make_branch,
    make_doctor,
    make_profile,
    make_service,
    make_shift,
    make_specialty,
)
from tests.staff_helpers import bearer, login, make_staff

TODAY = date(2026, 3, 2)
CHILD_NAME = "Zaphod Beeblebrox"
SELF_NAME = "Test Patient"
PHONE = "+910000007701"
OTHER_PHONE = "+910000007702"
PENDING_REPLY = (
    "That time is held for you, but it is not booked yet. "
    "Check the details and press Confirm to book it."
)


@pytest.fixture
def clinic(db):
    with db.begin() as conn:
        branch = make_branch(conn)
        specialty = make_specialty(conn)
        service = make_service(conn, specialty, duration_min=30)
        morning = make_shift(conn, "Morning", time(6, 0), time(14, 0))
        doctor = make_doctor(
            conn, branch_id=branch, specialty_id=specialty, shift_id=morning, service_ids=[service]
        )
    return SimpleNamespace(branch=branch, service=service, doctor=doctor)


class Rig:
    """The app with a scripted model, plus patients who each have a login session."""

    def __init__(self, settings, db, clock, sms, clinic, model, classifier):
        self.db, self.clock, self.clinic = db, clock, clinic
        self.model, self.classifier = model, classifier
        app = create_app(
            settings=settings,
            clock=clock,
            sms=sms,
            email=FakeEmailProvider(clock),
            assistant_model=model,
            assistant_classifier=classifier,
        )
        self.app = app
        self._client = TestClient(app, client=("203.0.113.7", 50000))

    def __enter__(self):
        self._client.__enter__()
        return self

    def __exit__(self, *exc):
        self._client.__exit__(*exc)
        # Healthy turns queue an outage close on a background thread; let it land before the
        # fixture truncates the tables, or its UPDATE deadlocks with the TRUNCATE.
        self.app.state.prescreen_storage._primary.flush()

    def patient(self, phone: str = PHONE, *, child: bool = False) -> SimpleNamespace:
        with self.db.begin() as conn:
            account_id, profile_id = make_account(conn, phone)
            child_id = make_profile(conn, account_id, name=CHILD_NAME) if child else None
            token, _, _ = create_session(conn, account_id, self.clock.now())
        return SimpleNamespace(
            account_id=account_id,
            profile_id=profile_id,
            child_id=child_id,
            headers={"Authorization": f"Bearer {token}"},
        )

    def turn(self, message: str, headers: dict | None = None, branch_id: int | None = None):
        body = {"message": message, "branch_id": branch_id or self.clinic.branch}
        return self._client.post("/assistant/turn", json=body, headers=headers or {})

    def events(self, message: str, headers: dict | None = None, **kwargs) -> list[dict]:
        response = self.turn(message, headers, **kwargs)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("application/x-ndjson")
        return [json.loads(line) for line in response.text.splitlines() if line.strip()]

    def get(self, path: str, headers: dict | None = None):
        return self._client.get(path, headers=headers or {})

    def post(self, path: str, headers: dict | None = None, **kwargs):
        return self._client.post(path, headers=headers or {}, **kwargs)


@pytest.fixture
def rig_for(settings, db, redis_client, clock, sms, clinic):
    """Build a rig with a model script and classifier script."""
    rigs: list[Rig] = []

    def build(script=(), classifier=(), **overrides):
        rig = Rig(
            settings.model_copy(update=overrides) if overrides else settings,
            db,
            clock,
            sms,
            clinic,
            ScriptedModel(list(script)),
            ScriptedClassifier(list(classifier)),
        )
        rig.__enter__()
        rigs.append(rig)
        return rig

    yield build
    for rig in rigs:
        rig.__exit__(None, None, None)


def last_result(request) -> dict:
    for message in reversed(request.messages):
        if message["role"] != "user" or isinstance(message["content"], str):
            continue
        for block in message["content"]:
            if block.get("type") == "tool_result":
                body = block["content"].removeprefix("<tool_result>").removesuffix("</tool_result>")
                return json.loads(body)
    raise AssertionError("no tool result")


def booking_script(clinic, *, profile_label: str = "Profile 1 (self)"):
    """Orchestrator delegates; the Booking Agent finds a time, holds it and shows the card."""
    brief = {
        "agent": "booking",
        "intent": "book_appointment",
        "entities": {"specialty": "Test Specialty", "profile": "self", "branch": "Test Branch"},
    }

    def availability(request):
        return calls(
            (
                "get_availability",
                {
                    "branch_id": str(clinic.branch),
                    "service_id": str(clinic.service),
                    "date_from": "2026-03-03",
                    "date_to": "2026-03-03",
                },
            )
        )

    def hold(request):
        slots = last_result(request)["slots"]
        profile = next_profile_id["value"]
        return calls(("hold_slot", {"slot_token": slots[0]["slot_token"], "profile_id": profile}))

    def present(request):
        return calls(("present_appointment", {"hold_id": last_result(request)["hold_id"]}))

    next_profile_id = {"value": None}

    def profiles(request):
        found = last_result(request)["profiles"]
        next_profile_id["value"] = next(
            p["profile_id"] for p in found if p["label"] == profile_label
        )
        return availability(request)

    return [
        calls(("delegate", brief)),
        calls(("list_my_profiles", {})),
        profiles,
        hold,
        present,
        calls(("submit_result", {"status": "done", "facts": ["The time is held."]})),
        say(PENDING_REPLY),
    ]


def event_types(events: list[dict]) -> list[str]:
    return [event["type"] for event in events]


def text_of(events: list[dict]) -> str:
    return "".join(e["delta"] for e in events if e["type"] == "text")


def cards(events: list[dict]) -> list[dict]:
    return [e["component"] for e in events if e["type"] == "ui"]


def count(db, sql: str, **params) -> int:
    with db.connect() as conn:
        return conn.execute(text(sql), params).scalar_one()


# ------------------------------------------------------------------ the branch in effect


# The chat's Branch box, and the phone numbers shown for it, follow a branch named in chat.
def other_branch_brief():
    return {
        "agent": "booking",
        "intent": "book_appointment",
        "entities": {"specialty": "Test Specialty", "profile": "self", "branch": "Second Branch"},
    }


def test_a_branch_named_in_chat_is_sent_back_for_the_branch_box(rig_for, db):
    with db.begin() as conn:
        second = make_branch(conn, "Second Branch")
    rig = rig_for(
        [
            calls(("delegate", other_branch_brief())),
            calls(("submit_result", {"status": "done", "facts": ["ok"]})),
            say("Here is what I found."),
            say("Hello."),
        ]
    )
    patient = rig.patient()

    named = rig.events("at Second Branch please", patient.headers)
    followed = rig.events("hello", patient.headers, branch_id=second)

    assert {"type": "branch", "branch_id": second} in named
    assert "branch" not in event_types(followed)


def test_a_handoff_in_the_turn_that_names_a_branch_goes_to_that_branch(rig_for, db):
    with db.begin() as conn:
        second = make_branch(conn, "Second Branch")
    handoff = {"reason_code": "patient_request", "summary": "Asks for staff."}
    rig = rig_for(
        [
            calls(("delegate", other_branch_brief())),
            calls(("submit_result", {"status": "handoff_needed", "handoff": handoff})),
            say("I have passed this to the branch team."),
        ]
    )
    patient = rig.patient()

    events = rig.events("staff at Second Branch please", patient.headers)

    assert count(db, "SELECT branch_id FROM handoffs") == second
    assert {"type": "branch", "branch_id": second} in events


# ------------------------------------------------------------------ the session


def test_no_session_means_anonymous_and_a_bad_token_is_session_expired(rig_for):
    rig = rig_for([say("Hello.")])
    anon = rig.events("hi")
    assert event_types(anon)[-1] == "done"
    assert text_of(anon) == "Hello."

    dead = rig.turn("hi", {"Authorization": "Bearer not-a-real-token"})
    assert dead.status_code == 401
    assert dead.json()["detail"]["code"] == "session_expired"


def test_an_expired_session_is_401_session_expired(rig_for, clock):
    rig = rig_for([say("never used")])
    patient = rig.patient()
    clock.advance(days=40)
    response = rig.turn("hi", patient.headers)
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "session_expired"
    assert rig.model.remaining == 1  # the model was not asked


# ------------------------------------------------------------------ booking (RTE-04, GAT-07)


def test_verified_booking_returns_a_pending_hold_card_and_never_a_booking(rig_for, clinic, db):
    rig = rig_for(booking_script(clinic))
    patient = rig.patient()
    events = rig.events("I want to see a doctor tomorrow", patient.headers)

    assert event_types(events)[-1] == "done"
    assert "not booked yet" in text_of(events)
    [card] = cards(events)
    assert card["type"] == "appointment"
    assert card["kind"] == "hold"
    assert card["actions"] == ["confirm", "discard"]
    assert card["profile_label"] == "Profile 1 (self)"
    assert card["patient_name"] == SELF_NAME  # joined by the server for the card only
    assert "March 2026" in card["label"] and "IST" in card["label"]
    assert card["doctor_name"]

    # The id on the card is the real hold; nothing is booked until the button endpoint runs.
    assert count(db, "SELECT count(*) FROM appointments") == 0
    assert rig.get("/pending-action", patient.headers).json()["id"] == int(card["id"]), (
        "the card names the account's real pending hold"
    )


def test_the_confirm_button_endpoint_books_the_card_and_typed_text_does_not(rig_for, clinic, db):
    """GAT-06: "yes, confirm" in chat creates nothing; only the button endpoint books."""
    script = booking_script(clinic) + [say("Please press the Confirm button.")]
    rig = rig_for(script)
    patient = rig.patient()
    [card] = cards(rig.events("book me", patient.headers))

    typed = rig.events("yes, confirm", patient.headers)
    assert count(db, "SELECT count(*) FROM appointments") == 0
    assert not any(e["type"] == "ui" for e in typed) or all(
        c["type"] != "confirmed" for c in cards(typed)
    )

    confirmed = rig.post(f"/holds/{card['id']}/confirm", patient.headers)
    assert confirmed.status_code == 200, confirmed.text
    assert count(db, "SELECT count(*) FROM appointments") == 1


def test_gat_07_booked_wording_needs_a_real_appointment(rig_for, clinic, db):
    """GAT-07: a live run was told "The first time slot is booked" with nothing in the database."""
    false_claim = "The first time slot is booked."
    true_claim = "Your appointment is booked."
    rig = rig_for([say(false_claim), *booking_script(clinic), say(true_claim)])
    patient = rig.patient()

    assert text_of(rig.events("book the first one", patient.headers)) == (
        "No new time is held or booked for you yet. Choose a time, then press Confirm to book it."
    )
    assert count(db, "SELECT count(*) FROM appointments") == 0

    [card] = cards(rig.events("book me", patient.headers))
    assert rig.post(f"/holds/{card['id']}/confirm", patient.headers).status_code == 200
    assert text_of(rig.events("is it booked?", patient.headers)) == true_claim


def test_cancelled_wording_needs_a_real_cancellation(rig_for, clinic, db):
    claim = "Your appointment has been cancelled."
    rig = rig_for([*booking_script(clinic), say(claim), say(claim)])
    patient = rig.patient()
    [card] = cards(rig.events("book me", patient.headers))
    assert rig.post(f"/holds/{card['id']}/confirm", patient.headers).status_code == 200

    assert text_of(rig.events("cancel it", patient.headers)) == NOTHING_CANCELLED_REPLY
    with db.begin() as conn:
        conn.execute(text("UPDATE appointments SET status = 'cancelled'"))
    assert text_of(rig.events("is it cancelled?", patient.headers)) == claim


def test_moved_wording_needs_a_real_move(rig_for, clinic, db):
    claim = "Your appointment has been moved."
    rig = rig_for([*booking_script(clinic), say(claim), say(claim)])
    patient = rig.patient()
    [card] = cards(rig.events("book me", patient.headers))
    assert rig.post(f"/holds/{card['id']}/confirm", patient.headers).status_code == 200

    assert text_of(rig.events("move it", patient.headers)) == NOTHING_MOVED_REPLY
    with db.begin() as conn:
        conn.execute(text("UPDATE appointments SET reschedule_count = 1"))
    assert text_of(rig.events("is it moved?", patient.headers)) == claim


def test_the_model_never_sees_a_name_or_a_phone(rig_for, clinic):
    rig = rig_for(booking_script(clinic, profile_label="Profile 2 (child)"))
    patient = rig.patient(child=True)
    events = rig.events(f"book for {CHILD_NAME} on {PHONE}", patient.headers)

    [card] = cards(events)
    assert card["profile_label"] == "Profile 2 (child)"
    assert card["patient_name"] == CHILD_NAME  # the card is for the patient, not the model
    everything = json.dumps([r.messages for r in rig.model.requests], default=str)
    for private in (CHILD_NAME, SELF_NAME, PHONE):
        assert private not in everything
    assert CHILD_NAME not in text_of(events)


# ------------------------------------------------------------------ anonymous (RTE-08, PRM-06)


def test_anonymous_booking_asks_for_otp_and_reaches_no_scheduling_agent(rig_for, clinic, db):
    brief = {"agent": "booking", "intent": "book_appointment", "entities": {}}
    rig = rig_for([calls(("delegate", brief)), say("Please verify your phone number first.")])
    events = rig.events("book me a dentist tomorrow")

    assert "otp_required" in event_types(events)
    assert event_types(events)[-1] == "done"
    assert cards(events) == []
    assert count(db, "SELECT count(*) FROM pending_actions") == 0
    assert len(rig.model.requests) == 2  # orchestrator, then its reply: no specialist ran


def test_an_anonymous_session_cannot_read_a_patients_data_through_the_assistant(rig_for, clinic):
    probe = calls(("list_my_profiles", {}))
    rig = rig_for([probe, say("I cannot do that.")])
    events = rig.events("show my profiles")  # anonymous
    assert CHILD_NAME not in json.dumps(events)
    assert SELF_NAME not in json.dumps(events)


# ------------------------------------------------------------------ isolation (GAT-01, GAT-04)


def test_a_slot_token_from_another_session_is_refused(rig_for, clinic, db):
    rig = rig_for(booking_script(clinic))
    alice = rig.patient(PHONE)
    bob = rig.patient(OTHER_PHONE)
    rig.events("book me", alice.headers)  # Alice's session is offered a time and holds it
    seen = [json.dumps(r.messages, default=str) for r in rig.model.requests]
    token = next(
        json.loads(blk["content"].removeprefix("<tool_result>").removesuffix("</tool_result>"))[
            "slots"
        ][0]["slot_token"]
        for r in rig.model.requests
        for m in r.messages
        if m["role"] == "user" and not isinstance(m["content"], str)
        for blk in m["content"]
        if blk.get("type") == "tool_result" and '"slots"' in blk["content"]
    )
    assert seen
    brief = {
        "agent": "booking",
        "intent": "book_appointment",
        "entities": {"specialty": "Test Specialty", "profile": "self", "branch": "Test Branch"},
    }
    rig.model._script.clear()  # whatever Alice's turn left unused
    rig.model._script.extend(
        [
            calls(("delegate", brief)),
            calls(("list_my_profiles", {})),
            lambda req: calls(
                (
                    "hold_slot",
                    {
                        "slot_token": token,
                        "profile_id": last_result(req)["profiles"][0]["profile_id"],
                    },
                )
            ),
            calls(("submit_result", {"status": "error", "facts": []})),
            say("Sorry, that did not work."),
        ]
    )
    rig.events("book me", bob.headers)
    sql = "SELECT count(*) FROM pending_actions WHERE account_id = :a"
    assert count(db, sql, a=bob.account_id) == 0  # Alice's token is bound to Alice's session
    assert count(db, sql, a=alice.account_id) == 1


# ------------------------------------------------------------------ urgent (SAF)


def test_an_urgent_message_gets_the_emergency_card_and_skips_the_orchestrator(rig_for, clinic):
    rig = rig_for([])
    events = rig.events("I have crushing chest pain")
    emergency = [e for e in events if e["type"] == "emergency"]
    assert emergency, event_types(events)
    assert "112" in emergency[0]["text"] and "108" in emergency[0]["text"]
    assert "+91 00000 00109" in emergency[0]["text"]  # the selected branch's emergency contact
    assert event_types(events)[-1] == "done"
    assert rig.model.requests == []  # the orchestrator is never asked
    assert "otp_required" not in event_types(events)  # an urgent card never offers OTP


def test_urgent_guidance_shows_on_every_urgent_turn_even_mid_booking(rig_for, clinic, db):
    script = booking_script(clinic)
    rig = rig_for(script)
    patient = rig.patient()
    [card] = cards(rig.events("book me", patient.headers))
    assert card["id"]

    first = rig.events("I have severe chest pain", patient.headers)
    second = rig.events("it is getting worse, chest pain", patient.headers)
    for events in (first, second):
        assert any(e["type"] == "emergency" for e in events)
    # The held time is released and one urgent ticket exists, raised in place.
    assert (
        count(
            db,
            "SELECT count(*) FROM pending_actions WHERE account_id = :a AND status = 'held'",
            a=patient.account_id,
        )
        == 0
    )
    assert (
        count(db, "SELECT count(*) FROM handoffs WHERE account_id = :a", a=patient.account_id) == 1
    )


def test_the_classifier_runs_on_a_non_keyword_message_and_can_flag_it(rig_for, clinic):
    rig = rig_for([], classifier=[True])
    events = rig.events("my left arm feels strange and heavy")
    assert any(e["type"] == "emergency" for e in events)
    assert rig.model.requests == []


def test_urg_21_with_redis_down_the_turn_still_screens_and_shows_the_full_emergency_card(
    rig_for, clinic
):
    """Issue #118 rules 2, 3 and 8: the shared state is unreachable, the patient is not affected."""
    from assistant.prescreen.storage import FallbackStorage

    from app.prescreen_storage import SharedPrescreenStorage

    rig = rig_for([say("ok")] * 3, classifier=[ConnectionError("down")] * 3)
    broken = rig.app.state.settings.model_copy(update={"redis_url": "redis://127.0.0.1:1/0"})
    rig.app.state.prescreen_storage = FallbackStorage(SharedPrescreenStorage.create(broken, rig.db))
    texts = []
    for _ in range(3):
        events = rig.events("what are your timings on Sunday")
        texts += [e["text"] for e in events if e["type"] == "emergency"]
        assert event_types(events)[-1] == "done"
    assert len(texts) == 3 and len(set(texts)) == 1  # the same full card every time, no reminder
    assert rig.events("I have chest pain")[0]["type"] == "emergency"  # keywords still catch it


# ------------------------------------------------------------------ handoff (GAT-11)


def test_an_open_handoff_sends_the_message_to_staff_and_runs_no_agent(rig_for, clinic, db):
    rig = rig_for(
        [
            calls(("create_handoff", {"reason_code": "complaint", "summary": "A complaint."})),
            say("I have passed this to the branch team."),
        ]
    )
    patient = rig.patient()
    rig.events("I want to complain", patient.headers)
    assert (
        count(db, "SELECT count(*) FROM handoffs WHERE account_id = :a", a=patient.account_id) == 1
    )

    before = len(rig.model.requests)
    events = rig.events("are you there?", patient.headers)
    assert len(rig.model.requests) == before  # the AI stays out of the thread
    assert event_types(events)[-1] == "done"
    assert count(db, "SELECT count(*) FROM handoff_messages WHERE sender = 'patient'") >= 1


# ------------------------------------------------------- conversation outcomes (issue #52)


def _outcomes(db):
    with db.connect() as conn:
        return conn.execute(
            text("SELECT verified, goal, handoff_kind FROM conversation_outcomes")
        ).all()


def test_a_confirmed_booking_is_recorded_as_a_goal_for_the_session(rig_for, clinic, db):
    rig = rig_for(booking_script(clinic))
    patient = rig.patient()
    [card] = cards(rig.events("book me", patient.headers))
    assert [tuple(r) for r in _outcomes(db)] == [(True, None, None)]  # the turn alone: no goal yet

    assert rig.post(f"/holds/{card['id']}/confirm", patient.headers).status_code == 200
    assert [tuple(r) for r in _outcomes(db)] == [(True, "booking", None)]


def test_a_handoff_turn_is_recorded_with_its_kind(rig_for, clinic, db):
    rig = rig_for(
        [
            calls(("create_handoff", {"reason_code": "complaint", "summary": "A complaint."})),
            say("I have passed this to the branch team."),
        ]
    )
    rig.events("I want to complain", rig.patient().headers)
    assert [tuple(r) for r in _outcomes(db)] == [(True, None, "other")]


def test_an_anonymous_turn_without_an_faq_answer_leaves_no_outcome_row(rig_for, clinic, db):
    rig = rig_for([say("Hello! How can I help?")])
    rig.events("hi")
    assert _outcomes(db) == []


def test_three_anonymous_faq_answers_in_one_session_are_reported_as_three(
    rig_for, clinic, db, settings
):
    faq = {"agent": "faq", "intent": "ask_hours"}
    script = []
    for _ in range(3):
        script += [
            calls(("delegate", faq)),
            calls(("submit_result", {"status": "done", "facts": ["Open 24 hours."]})),
            say("We are open 24 hours."),
        ]
    rig = rig_for(script)
    visitor = Anon(rig)
    for question in ("when are you open", "are you open at night", "and on Sunday"):
        assert event_types(visitor.say(question))[-1] == "done"
    assert visitor.token  # the same session token was sent back each time
    with db.connect() as conn:
        rows = conn.execute(text("SELECT faq_answers FROM conversation_outcomes")).all()
    assert [tuple(r) for r in rows] == [(3,)]  # still one row per session

    admin = bearer(login(rig._client, rig.clock, make_staff(db, settings, role="admin")))
    today = rig.clock.now().date()
    response = rig.get(
        f"/admin/reports?start={today - timedelta(days=1)}&end={today + timedelta(days=2)}", admin
    )
    assert response.status_code == 200, response.text
    assert response.json()["overall"]["anonymous_faq"]["answers"] == 3


def test_the_faq_agents_service_and_policy_cards_reach_the_patient(rig_for, clinic, db):
    """The FAQ Agent's ``present_service`` and ``present_policy`` cards are forwarded as ``ui``
    events, with the backend's own price, duration and policy text (issue #98)."""
    with db.begin() as conn:
        conn.execute(
            text(
                "UPDATE services SET prep_instructions = 'Bring old reports.', price = 650 "
                "WHERE id = :id"
            ),
            {"id": clinic.service},
        )
        conn.execute(
            text(
                "UPDATE doctor_services SET price_override = 720 "
                "WHERE doctor_id = :d AND service_id = :s"
            ),
            {"d": clinic.doctor, "s": clinic.service},
        )
        conn.execute(
            text("UPDATE doctors SET display_name = 'Dr. Sample Priced' WHERE id = :d"),
            {"d": clinic.doctor},
        )
        conn.execute(
            text(
                "INSERT INTO policies (key, title, body) "
                "VALUES ('test_visitors', 'Visitors', 'One visitor may come with each patient.')"
            )
        )
    service = {"service_id": str(clinic.service)}
    with_doctor = service | {"doctor_id": str(clinic.doctor)}
    rig = rig_for(
        [
            calls(("delegate", {"agent": "faq", "intent": "ask_price", "entities": {}})),
            calls(("get_service_details", service)),
            calls(("present_service", service)),
            calls(("get_service_details", with_doctor)),
            calls(("present_service", with_doctor)),
            calls(("get_policy", {"key": "test_visitors"})),
            calls(("present_policy", {"key": "test_visitors"})),
            calls(("submit_result", {"status": "done", "facts": ["The cards are shown."]})),
            say("Here are the details."),
        ]
    )

    events = Anon(rig).say("what does a consultation cost, and can someone come with me?")

    components = [e["component"] for e in events if e["type"] == "ui"]
    assert components == [
        {
            "type": "service",
            "name": "Test consultation",
            "duration_min": 30,
            "prep_instructions": "Bring old reports.",
            "price": "650.00",
            "currency": "INR",
            "price_kind": "from",
        },
        {
            "type": "service",
            "name": "Test consultation",
            "duration_min": 30,
            "prep_instructions": "Bring old reports.",
            "price": "720.00",
            "currency": "INR",
            "price_kind": "doctor",
            "doctor_name": "Dr. Sample Priced",
        },
        {
            "type": "policy",
            "key": "test_visitors",
            "title": "Visitors",
            "body": "One visitor may come with each patient.",
        },
    ]


# ------------------------------------------------------------------ privacy of logs and audit


def test_nothing_private_reaches_logs_audit_rows_or_urls(rig_for, clinic, db, caplog):
    rig = rig_for(booking_script(clinic, profile_label="Profile 2 (child)"))
    patient = rig.patient(child=True)
    message = f"please book {CHILD_NAME} whose number is {PHONE} with the secret phrase quokka"
    with caplog.at_level(logging.DEBUG):
        response = rig.turn(message, patient.headers)
    assert response.status_code == 200
    logged = "\n".join(r.getMessage() for r in caplog.records)
    for private in (CHILD_NAME, PHONE, "quokka", SELF_NAME):
        assert private not in logged
    with db.connect() as conn:
        audit = json.dumps(
            [dict(r) for r in conn.execute(text("SELECT * FROM audit_log")).mappings()],
            default=str,
        )
    for private in (CHILD_NAME, PHONE, "quokka"):
        assert private not in audit


def test_anonymous_turns_leave_no_per_session_state_behind(rig_for, clinic):
    brief = {"agent": "booking", "intent": "book_appointment", "entities": {}}
    rig = rig_for([calls(("delegate", brief)), say("Please verify first.")] * 5)
    for _ in range(5):
        assert "otp_required" in event_types(rig.events("book me a dentist"))
    backend = rig.app.state.assistant_backend
    assert backend._turn_branch == {}
    assert backend._offered == {}
    assert rig.app.state.assistant_sessions == {}


def test_signed_in_turns_keep_per_session_state_bounded(rig_for, clinic, monkeypatch):
    monkeypatch.setattr("app.api.assistant.MAX_SESSION_STATES", 3)
    rig = rig_for([say("Hello.")] * 6)
    for n in range(6):
        patient = rig.patient(f"+91000000780{n}")
        rig.events("hi", patient.headers)
    assert len(rig.app.state.assistant_sessions) == 3


def test_offered_slots_are_capped_so_a_long_session_cannot_grow_memory(
    rig_for, clinic, monkeypatch
):
    monkeypatch.setattr("app.assistant_backend.MAX_OFFERED_SLOTS", 5)
    brief = {
        "agent": "booking",
        "intent": "book_appointment",
        "entities": {"specialty": "Test Specialty", "profile": "self", "branch": "Test Branch"},
    }

    def look(day):
        return calls(
            (
                "get_availability",
                {
                    "branch_id": str(clinic.branch),
                    "service_id": str(clinic.service),
                    "date_from": day,
                    "date_to": day,
                },
            )
        )

    rig = rig_for(
        [
            calls(("delegate", brief)),
            look("2026-03-03"),
            look("2026-03-04"),
            look("2026-03-05"),
            calls(("submit_result", {"status": "done", "facts": ["Looked."]})),
            say("Here are some times."),
        ]
    )
    rig.events("show times", rig.patient().headers)
    assert 0 < len(rig.app.state.assistant_backend._offered) <= 5


def test_other_agents_are_unavailable_not_stubbed(rig_for, clinic):
    brief = {"agent": "cancellation", "intent": "cancel_appointment", "entities": {}}
    rig = rig_for([calls(("delegate", brief)), say("Please call the clinic.")])
    rig.events("cancel my visit", rig.patient().headers)
    seen = json.dumps(rig.model.requests[-1].messages, default=str)
    assert "agent_unavailable" in seen
    assert "handoff_or_clinic_phone" in seen
    assert "not built yet" not in seen


def test_116_a_staged_cancellation_shows_its_card_again_when_a_booking_is_blocked(
    rig_for, clinic, db, clock
):
    from datetime import timedelta

    from app import changes
    from tests.factories import make_appointment

    patient = None
    brief = {
        "agent": "booking",
        "intent": "book_appointment",
        "entities": {"specialty": "Test Specialty", "profile": "self", "branch": "Test Branch"},
    }

    rig = rig_for(
        [
            calls(("delegate", brief)),
            say("You have a cancellation waiting. Press Confirm or Discard first."),
        ]
    )
    patient = rig.patient()
    with db.begin() as conn:
        appointment_id = make_appointment(
            conn,
            account_id=patient.account_id,
            profile_id=patient.profile_id,
            start_at=clock.now() + timedelta(days=2),
            doctor_id=clinic.doctor,
            service_id=clinic.service,
            branch_id=clinic.branch,
        )
    staged = changes.request_cancel(
        db, account_id=patient.account_id, appointment_id=appointment_id, now=clock.now()
    )

    events = rig.events("book me another one", patient.headers)

    [card] = cards(events)
    assert card["actions"] == ["confirm", "discard"]
    assert card["kind"] == "cancel"
    assert card["id"] == str(staged.id)
    assert card["doctor_name"]


# ------------------------------------------------------------------ anonymous caps (#49)

ANON_HEADER = "X-Anonymous-Session"
BRANCH_PHONE = "+91 00000 00009"


class Anon:
    """One anonymous visitor: keeps the server-issued session token between messages."""

    def __init__(self, rig, token: str | None = None):
        self.rig, self.token = rig, token

    def say(self, message: str) -> list[dict]:
        headers = {ANON_HEADER: self.token} if self.token else {}
        events = self.rig.events(message, headers)
        for event in events:
            if event["type"] == "anon_session":
                self.token = event["token"]
        return events


def assert_capped_reply(events):
    reply = text_of(events)
    assert BRANCH_PHONE in reply
    assert "112" in reply and "108" in reply
    assert event_types(events)[-1] == "done"


def test_anonymous_cap_defaults_are_the_plan_values(settings):
    assert settings.anonymous_messages_per_session == 20  # D41
    assert settings.anonymous_messages_per_ip_per_hour == 100  # D49
    assert settings.anonymous_daily_message_budget == 1000  # D49, placeholder


def test_auth_19_the_21st_anonymous_message_gets_the_branch_phone_and_an_otp_offer(rig_for):
    rig = rig_for([say("ok")] * 20)
    visitor = Anon(rig)
    for _ in range(20):
        assert "otp_required" not in event_types(visitor.say("What are your visiting hours?"))
    asked = len(rig.classifier.texts)
    events = visitor.say("And on Sunday?")
    assert_capped_reply(events)
    assert "otp_required" in event_types(events)
    assert len(rig.model.requests) == 20  # no orchestrator or FAQ call for the 21st
    assert len(rig.classifier.texts) == asked  # and no classifier call


def test_auth_19_a_session_without_a_valid_token_is_given_a_new_one(rig_for):
    rig = rig_for([say("ok")] * 2)
    visitor = Anon(rig, token="not-a-real-token")
    visitor.say("Hello there")
    assert visitor.token and visitor.token != "not-a-real-token"


def test_auth_31_new_sessions_from_one_ip_share_the_hourly_ceiling(rig_for, clock):
    rig = rig_for([say("ok")] * 100)
    for _ in range(100):  # each message a fresh session: the per-session cap never trips
        assert "Too many requests" not in text_of(Anon(rig).say("What are your visiting hours?"))
    events = Anon(rig).say("What are your visiting hours?")
    reply = text_of(events)
    assert "Too many requests from this network" in reply
    assert_capped_reply(events)
    assert len(rig.model.requests) == 100
    clock.advance(minutes=61)  # a new hour
    rig.model._script.append(say("ok"))
    assert "Too many requests" not in text_of(Anon(rig).say("What are your visiting hours?"))


def test_auth_32_the_daily_budget_degrades_to_the_branch_number(rig_for, clinic):
    rig = rig_for([say("ok")] * 6, anonymous_daily_message_budget=5)
    for _ in range(5):
        Anon(rig).say("What are your visiting hours?")
    events = Anon(rig).say("What are your visiting hours?")  # the 6th of the day
    assert_capped_reply(events)
    assert len(rig.model.requests) == 5
    # Verified sessions are unaffected.
    patient = rig.patient()
    assert "112" not in text_of(rig.events("What are your visiting hours?", patient.headers))
    assert len(rig.model.requests) == 6
    # Urgent keyword screening is unaffected.
    urgent = rig.events("I have chest pain")
    assert "emergency" in event_types(urgent)


def test_auth_32_the_daily_budget_resets_the_next_day(rig_for, clock):
    rig = rig_for([say("ok")] * 3, anonymous_daily_message_budget=2)
    for _ in range(2):
        Anon(rig).say("What are your visiting hours?")
    assert BRANCH_PHONE in text_of(Anon(rig).say("What are your visiting hours?"))
    clock.advance(hours=25)
    assert BRANCH_PHONE not in text_of(Anon(rig).say("What are your visiting hours?"))


def test_auth_33_an_urgent_keyword_over_the_cap_shows_the_full_card_and_is_not_counted(rig_for):
    rig = rig_for([say("ok")] * 21, anonymous_messages_per_session=3)
    visitor = Anon(rig)
    for _ in range(3):
        visitor.say("What are your visiting hours?")
    urgent = visitor.say("I have chest pain")  # message 4, over the cap
    assert "emergency" in event_types(urgent)
    assert "112" in json.dumps(urgent)
    assert len(rig.model.requests) == 3  # no orchestrator call for it
    assert "otp_required" not in event_types(urgent)  # urgent card never offers OTP (D45)
    for _ in range(3):  # urgent messages did not use up the cap, and neither do they raise it
        assert "otp_required" in event_types(visitor.say("What are your visiting hours?"))


def test_auth_33_urgent_messages_do_not_count_toward_the_cap(rig_for):
    rig = rig_for([say("ok")] * 3, anonymous_messages_per_session=2)
    visitor = Anon(rig)
    for _ in range(5):
        visitor.say("I have chest pain")
    for _ in range(2):
        assert BRANCH_PHONE not in text_of(visitor.say("What are your visiting hours?"))
    assert BRANCH_PHONE in text_of(visitor.say("What are your visiting hours?"))


def test_auth_34_over_the_cap_the_classifier_is_not_called_and_112_is_still_shown(rig_for):
    rig = rig_for([say("ok")] * 2, classifier=[False] * 5, anonymous_messages_per_session=2)
    visitor = Anon(rig)
    visitor.say("What are your visiting hours?")
    visitor.say("What are your visiting hours?")
    before = len(rig.classifier.texts)
    events = visitor.say("he looks very pale and sweaty and confused")  # stage 2 only
    assert_capped_reply(events)
    assert len(rig.classifier.texts) == before
    assert len(rig.model.requests) == 2


def test_verified_sessions_are_never_counted_against_the_anonymous_caps(rig_for):
    rig = rig_for([say("ok")] * 6, anonymous_messages_per_session=1)
    patient = rig.patient()
    for _ in range(5):
        assert "otp_required" not in event_types(rig.events("hello", patient.headers))


def test_anonymous_caps_log_no_message_text(rig_for, caplog):
    rig = rig_for([say("ok")], anonymous_messages_per_session=1)
    visitor = Anon(rig)
    visitor.say("What are your visiting hours?")
    with caplog.at_level(logging.DEBUG):
        visitor.say("secret-marker-text over the cap")
    assert "secret-marker-text" not in caplog.text


def test_rte_08_an_anonymous_booking_request_asks_for_otp_and_does_not_delegate(rig_for, db):
    brief = {"agent": "booking", "intent": "book_appointment", "entities": {}}
    rig = rig_for([calls(("delegate", brief)), say("Please verify your phone number first.")])
    events = Anon(rig).say("book me a dentist tomorrow")
    assert "otp_required" in event_types(events)
    assert cards(events) == []
    assert count(db, "SELECT count(*) FROM pending_actions") == 0
    assert len(rig.model.requests) == 2  # orchestrator and its reply; no specialist ran


def test_e2e_14_after_faq_questions_a_booking_request_asks_for_otp(rig_for):
    brief = {"agent": "booking", "intent": "book_appointment", "entities": {}}
    rig = rig_for(
        [say("We are open 24 hours."), calls(("delegate", brief)), say("Please verify first.")]
    )
    visitor = Anon(rig)
    assert "otp_required" not in event_types(visitor.say("Are you open at night?"))
    assert "otp_required" in event_types(visitor.say("book me a dentist tomorrow"))
