"""The patient privacy pages (#172) keep their wording in frontend/src/legal-text.json.

These checks hold that file to the backend's own rules, with no database: the next-step text on the
deletion page agrees with what the deletion confirmation says (plan 12, D35), and no deadline is
promised because the plan sets none. The wording is a DRAFT for the legal advisor (#23).
"""

import json
import re
from pathlib import Path

from app.privacy import DONE_MESSAGE, KEPT_MESSAGE

TEXT = json.loads(
    (Path(__file__).resolve().parents[2] / "frontend/src/legal-text.json").read_text()
)
DELETION = " ".join(
    TEXT["deletion"]["deletedNow"] + TEXT["deletion"]["kept"] + TEXT["deletion"]["next"]
).lower()


def test_the_deletion_page_names_what_the_confirmation_names():
    for phrase in ("chats", "memory", "reminders", "front desk", "manually"):
        assert phrase in DELETION
    assert "reminders" in KEPT_MESSAGE and "front desk" in KEPT_MESSAGE
    assert "token" in DELETION and "retention period ends" in DELETION
    assert "confirmed future appointments stay" in DELETION


def test_the_page_promises_no_deadline_the_plan_does_not_set():
    everything = json.dumps(TEXT).lower()
    assert not re.search(
        r"within \d|\d+ (working )?(hours?|days?) (of|after)|immediately", everything
    )
    assert "remain" not in DONE_MESSAGE.lower()


def test_the_wording_is_marked_draft_and_the_complaint_contact_is_a_placeholder():
    assert "draft" in TEXT["_status"].lower() and "#23" in TEXT["_status"]
    assert "draft" in TEXT["draftLabel"].lower()
    contact = TEXT["complaint"]["contact"]
    assert "to be filled in" in contact.lower()
    assert not re.search(r"\d{5,}|@", contact)  # no invented phone number or email
