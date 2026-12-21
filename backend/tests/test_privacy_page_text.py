"""The patient privacy pages (#172) keep their wording in frontend/src/legal-text.json.

These checks hold that file to the backend's own rules, with no database: the next-step text on the
deletion page agrees with what the deletion confirmation says (plan 12, D35), and no deadline is
promised because the plan sets none. The wording is a DRAFT for the legal advisor (#23).
"""

import json
import re
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from app.defaults import RETENTION
from app.privacy import DONE_MESSAGE, KEPT_MESSAGE
from tests.factories import make_account
from tests.test_privacy import (
    PHONE_B,
    PLACEHOLDER,
    _patient_with_everything,
    _request_deletion,
    _staff_inbox,
    _two_branch_patient,
    scalar,
)

TEXT = json.loads(
    (Path(__file__).resolve().parents[2] / "frontend/src/legal-text.json").read_text()
)
DELETION = TEXT["deletion"]


def test_the_wording_file_no_longer_carries_copies_of_the_server_confirmations():
    # The page shows the server's own message (DeleteData renders done.message), so a copy in the
    # wording file would be a second source that nothing reads.
    assert "doneMessage" not in DELETION and "keptMessage" not in DELETION


@pytest.mark.usefixtures("seeded_db")
def test_the_deletion_page_text_describes_what_the_endpoint_really_does(client, sms, db, clock):
    """The sections the page shows before the patient confirms (deletedNow, kept, next)."""
    account_id, _self, _child, _spare, appointment_id = _patient_with_everything(db, clock)
    with db.begin() as conn:
        conn.execute(
            text("UPDATE patient_accounts SET consent_flags = '{\"sms\": true}' WHERE id = :a"),
            {"a": account_id},
        )
        conn.execute(
            text(
                "INSERT INTO notifications (account_id, type, channel, status, appointment_id, "
                "due_at) VALUES (:a, 'reminder_24h', 'sms', 'scheduled', :ap, :due)"
            ),
            {"a": account_id, "ap": appointment_id, "due": clock.now() + timedelta(days=1)},
        )

    response = _request_deletion(client, sms)

    deleted_now = DELETION["deletedNow"]
    kept = DELETION["kept"]
    nxt = DELETION["next"]
    # deletedNow[0]: chats and memory; [1]: front-desk ticket text; [2]: the SMS choice.
    assert "chats" in deleted_now[0] and "memory" in deleted_now[0]
    assert scalar(db, "SELECT count(*) FROM chat_messages WHERE account_id = :a", a=account_id) == 0
    assert scalar(db, "SELECT count(*) FROM memory_facts WHERE account_id = :a", a=account_id) == 0
    assert "front desk" in deleted_now[1]
    assert scalar(db, "SELECT count(*) FROM handoffs WHERE summary IS NOT NULL") == 0
    assert scalar(db, "SELECT count(*) FROM handoff_messages") == 0
    assert "SMS choices" in deleted_now[2]
    assert (
        scalar(db, "SELECT consent_flags::text FROM patient_accounts WHERE id = :a", a=account_id)
        == "{}"
    )
    # kept[0]: name and phone become a token.
    assert "token" in kept[0]
    assert PHONE_B not in scalar(
        db, "SELECT phone FROM patient_accounts WHERE id = :a", a=account_id
    )
    # kept[1]: appointment rows stay for the retention period set in the defaults.
    days = dict(RETENTION)["appointment_record"]
    assert f"{days // 365} years from the visit date" in kept[1]
    assert scalar(db, "SELECT count(*) FROM appointments WHERE id = :i", i=appointment_id) == 1
    # kept[2]: future appointments stay and reminders stop.
    assert "future appointments stay" in kept[2] and "reminders stop" in kept[2]
    status = scalar(
        db, "SELECT status FROM notifications WHERE appointment_id = :i", i=appointment_id
    )
    assert status == "cancelled"
    # next[0]: the front desk is told so it can handle them manually.
    assert "front desk is told" in nxt[0] and "manually" in nxt[0]
    assert scalar(db, "SELECT count(*) FROM handoffs WHERE reason_code = 'deletion_requested'") == 1
    # next[1]: signed out.
    assert "signed out" in nxt[1]
    assert (
        scalar(db, "SELECT count(*) FROM patient_sessions WHERE account_id = :a", a=account_id) == 0
    )
    assert response.json()["message"] == KEPT_MESSAGE


@pytest.mark.usefixtures("seeded_db")
def test_a_deletion_with_upcoming_appointments_returns_the_kept_wording_and_tells_the_front_desk(
    client, sms, db, clock, settings
):
    first, _other, _here, _there = _two_branch_patient(db, clock)

    response = _request_deletion(client, sms)

    assert response.json()["message"] == KEPT_MESSAGE
    assert scalar(db, "SELECT count(*) FROM handoffs WHERE reason_code = 'deletion_requested'") == 2
    assert scalar(db, "SELECT count(*) FROM handoffs WHERE summary IS NOT NULL") == 0
    assert scalar(db, "SELECT count(*) FROM handoff_messages") == 0
    inbox, _ = _staff_inbox(client, db, settings, clock, first)
    assert [h["placeholder"] for h in inbox] == [PLACEHOLDER]
    assert PHONE_B not in str(inbox)


@pytest.mark.usefixtures("seeded_db")
def test_a_deletion_with_nothing_upcoming_returns_the_done_wording_and_no_ticket(
    client, sms, db, clock
):
    with db.begin() as conn:
        make_account(conn, PHONE_B)

    response = _request_deletion(client, sms)

    assert response.json()["message"] == DONE_MESSAGE
    assert scalar(db, "SELECT count(*) FROM handoffs") == 0


def test_the_pre_delete_wording_agrees_with_the_backends_own_confirmation_text():
    """What the patient reads before confirming must say what app.privacy tells them afterwards."""
    done, kept_msg = DONE_MESSAGE.lower(), KEPT_MESSAGE.lower()
    deleted_now = " ".join(DELETION["deletedNow"]).lower()
    kept = DELETION["kept"]
    nxt = DELETION["next"]
    # Chats and memory are deleted: both confirmations say it, and so does the page.
    for word in ("chats", "memory"):
        assert word in done and word in kept_msg and word in deleted_now
    # Appointments remain (confirmation) / stay (page); reminders stop; the front desk is told.
    assert "upcoming appointments remain" in kept_msg and "appointments stay" in kept[2].lower()
    assert "reminders" in kept_msg and "stopped" in kept_msg and "reminders stop" in kept[2].lower()
    assert "front desk has been told" in kept_msg and "front desk is told" in nxt[0].lower()
    assert "handle them" in kept_msg and "manually" in nxt[0].lower()
    # With nothing upcoming the confirmation makes none of those claims.
    assert not any(w in done for w in ("remain", "reminders", "front desk"))


def test_the_page_promises_no_deadline_the_plan_does_not_set():
    everything = json.dumps(TEXT).lower()
    assert not re.search(
        r"within \d|\d+ (working )?(hours?|days?) (of|after)|immediately"
        r"|within (a|the next) (day|week|month)"
        r"|(one|two|three|few|several) (working )?(days?|weeks?)"
        r"|by (tomorrow|monday|tuesday|wednesday|thursday|friday|next week)|same day|next day",
        everything,
    )
    assert "remain" not in DONE_MESSAGE.lower()


def test_the_wording_is_marked_draft_and_the_complaint_contact_is_a_placeholder():
    assert "draft" in TEXT["_status"].lower() and "#23" in TEXT["_status"]
    assert "draft" in TEXT["draftLabel"].lower()
    contact = TEXT["complaint"]["contact"]
    assert "to be filled in" in contact.lower()
    assert not re.search(r"\d{5,}|@", contact)  # no invented phone number or email
