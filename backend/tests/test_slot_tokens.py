"""Slot tokens (plan section 7, 8.5 gate 1; AVL-12, AVL-13).

A token is signed, bound to the session it was issued to, and expires after 10 minutes
(the ``slot_token_minutes`` policy). ``hold_slot`` and ``request_reschedule`` (later slices)
accept only tokens that ``verify_slot_token`` passes.
"""

from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import text

from app.slot_tokens import InvalidSlotToken, SlotClaims, issue_slot_token, verify_slot_token
from tests.auth_helpers import bearer, login, phone
from tests.factories import make_branch, make_doctor, make_service, make_shift, make_specialty

SECRET = "unit-test-secret-unit-test-secret"
NOW = datetime(2026, 3, 2, 3, 30, tzinfo=UTC)
CLAIMS = SlotClaims(
    branch_id=1,
    doctor_id=2,
    service_id=3,
    start_at=datetime(2026, 3, 3, 3, 30, tzinfo=UTC),
    end_at=datetime(2026, 3, 3, 4, 0, tzinfo=UTC),
)


def issue(session_id="session-a", now=NOW, ttl_minutes=10):
    return issue_slot_token(SECRET, session_id, CLAIMS, now=now, ttl=timedelta(minutes=ttl_minutes))


def test_a_valid_token_returns_the_slot_it_was_issued_for():
    assert verify_slot_token(SECRET, "session-a", issue(), now=NOW) == CLAIMS


def test_a_token_expires_after_ten_minutes():
    token = issue()
    assert verify_slot_token(SECRET, "session-a", token, now=NOW + timedelta(minutes=9, seconds=59))
    with pytest.raises(InvalidSlotToken, match="expired"):
        verify_slot_token(SECRET, "session-a", token, now=NOW + timedelta(minutes=10))


def test_a_token_from_another_session_is_rejected():
    with pytest.raises(InvalidSlotToken, match="session"):
        verify_slot_token(SECRET, "session-b", issue(), now=NOW)


def test_a_token_signed_with_another_secret_is_rejected():
    other = issue_slot_token(
        "another-secret-another-secret-00", "session-a", CLAIMS, now=NOW, ttl=timedelta(minutes=10)
    )
    with pytest.raises(InvalidSlotToken, match="signature"):
        verify_slot_token(SECRET, "session-a", other, now=NOW)


def test_a_tampered_token_is_rejected():
    payload, signature = issue().split(".")
    swapped = payload[:-2] + ("AA" if not payload.endswith("AA") else "BB")
    for bad in (
        f"{swapped}.{signature}",
        f"{payload}.{signature[:-2]}AA",
        payload,
        "",
        "a.b.c",
        ".",
    ):
        with pytest.raises(InvalidSlotToken):
            verify_slot_token(SECRET, "session-a", bad, now=NOW)


def test_non_ascii_tokens_are_rejected_cleanly():
    # A client controls the token text; it must never escape as UnicodeEncodeError or TypeError.
    payload, signature = issue().split(".")
    for bad in (f"é{payload}.{signature}", f"{payload}.{signature[:-1]}é", "é.é", "\u202e.\u202e"):
        with pytest.raises(InvalidSlotToken):
            verify_slot_token(SECRET, "session-a", bad, now=NOW)


def test_a_token_does_not_contain_the_session_id_in_the_clear():
    assert "session-a" not in issue()


@pytest.fixture
def clinic(db):
    with db.begin() as conn:
        branch = make_branch(conn)
        specialty = make_specialty(conn)
        service = make_service(conn, specialty)
        shift = make_shift(conn, "Morning", time(6, 0), time(14, 0))
        doctor = make_doctor(
            conn, branch_id=branch, specialty_id=specialty, shift_id=shift, service_ids=[service]
        )
    return {"branch": branch, "service": service, "doctor": doctor}


def get_slots(client, clinic, session: dict):
    tomorrow = date(2026, 3, 3).isoformat()
    response = client.get(
        "/availability",
        params={
            "branch_id": clinic["branch"],
            "service_id": clinic["service"],
            "date_from": tomorrow,
            "date_to": tomorrow,
        },
        headers=bearer(session),
    )
    assert response.status_code == 200
    return response.json()["slots"]


@pytest.fixture
def alice(client, sms):
    return login(client, sms, phone(1))


@pytest.fixture
def bob(client, sms):
    return login(client, sms, phone(2))


def test_avl_12_availability_returns_signed_session_bound_tokens_that_last_ten_minutes(
    client, clinic, settings, clock, alice, bob
):
    slot = get_slots(client, clinic, alice)[0]
    mine, theirs = str(alice["session_id"]), str(bob["session_id"])
    claims = verify_slot_token(
        settings.slot_token_secret, mine, slot["slot_token"], now=clock.now()
    )
    assert claims.doctor_id == clinic["doctor"]
    assert claims.service_id == clinic["service"]
    assert claims.branch_id == clinic["branch"]
    assert claims.start_at == datetime.fromisoformat(slot["start_at"])
    assert claims.end_at == datetime.fromisoformat(slot["end_at"])
    assert datetime.fromisoformat(slot["expires_at"]) == clock.now() + timedelta(minutes=10)
    # Bound to the session that asked: another logged-in patient's session cannot use it.
    with pytest.raises(InvalidSlotToken):
        verify_slot_token(settings.slot_token_secret, theirs, slot["slot_token"], now=clock.now())
    # Expires after 10 minutes on the controllable clock.
    clock.advance(minutes=10)
    with pytest.raises(InvalidSlotToken, match="expired"):
        verify_slot_token(settings.slot_token_secret, mine, slot["slot_token"], now=clock.now())


def test_116_expires_at_is_the_moment_the_token_stops_working(
    client, clinic, settings, clock, alice
):
    clock.advance(milliseconds=500)  # a clock that is not on a whole second
    slot = get_slots(client, clinic, alice)[0]
    mine = str(alice["session_id"])
    expires_at = datetime.fromisoformat(slot["expires_at"])
    just_before = expires_at - timedelta(microseconds=1)
    assert verify_slot_token(settings.slot_token_secret, mine, slot["slot_token"], now=just_before)
    with pytest.raises(InvalidSlotToken, match="expired"):
        verify_slot_token(settings.slot_token_secret, mine, slot["slot_token"], now=expires_at)


def test_the_token_lifetime_follows_the_policy(client, clinic, db, clock, alice):
    with db.begin() as conn:
        conn.execute(text("UPDATE policies SET value = '3' WHERE key = 'slot_token_minutes'"))
    slot = get_slots(client, clinic, alice)[0]
    assert datetime.fromisoformat(slot["expires_at"]) == clock.now() + timedelta(minutes=3)


def test_each_session_gets_its_own_tokens(client, clinic, alice, bob):
    first = get_slots(client, clinic, alice)[0]["slot_token"]
    second = get_slots(client, clinic, bob)[0]["slot_token"]
    assert first != second
