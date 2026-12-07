"""Memory: scheduling preferences only (plan 8.5 gate 11 and 8.7).

One server step writes memory after a normal turn, from what the patient typed and never from
tool results or specialist output. The write filter accepts four keys, each with its own value
shape, and refuses anything that looks like a health detail, an identifier or a number. Saved
facts are checked again when they are read, so a bad row planted in storage is dropped.
"""

from __future__ import annotations

import re
from typing import Any

ALLOWED_KEYS = frozenset(
    {"preferred_branch", "preferred_doctor", "preferred_time_of_day", "reminder_channel"}
)
MAX_VALUE_LENGTH = 40
TIMES_OF_DAY = frozenset({"morning", "afternoon", "evening", "night"})
REMINDER_CHANNELS = frozenset({"sms"})  # SMS only at launch (plan A6)

_BRANCH_ID = re.compile(r"branch-[1-9]\d?")
_DOCTOR = re.compile(r"(?:Dr\.?\s+)?[A-Za-z][A-Za-z .'-]{1,38}")
_HEALTH = re.compile(
    r"\b(?:diabet|insulin|metformin|cancer|tumou?r|asthma|hypertens|blood|cholesterol|thyroid|"
    r"pregnan|hiv|depress|anxi|pain|fever|cough|symptom|diagnos|medic|tablet|pill|dose|allerg|"
    r"surger|heart|stroke|infect|condition|disease|chest|sugar|epilep|arthrit|asthm)\w*",
    re.I,
)


def check_preference(key: str, value: Any, branch_ids: set[str] | None = None) -> str | None:
    """The cleaned value, or None when the filter refuses it."""
    if key not in ALLOWED_KEYS or not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > MAX_VALUE_LENGTH or _HEALTH.search(value):
        return None
    if key == "preferred_time_of_day":
        return value.lower() if value.lower() in TIMES_OF_DAY else None
    if key == "reminder_channel":
        return value.lower() if value.lower() in REMINDER_CHANNELS else None
    if key == "preferred_branch":
        known = branch_ids is None or value in branch_ids
        return value if _BRANCH_ID.fullmatch(value) and known else None
    if not _DOCTOR.fullmatch(value):  # no digits, so nothing shaped like an ID or a number
        return None
    return re.sub(r"^dr\.?\s+", "Dr. ", value, flags=re.I)


def safe_preferences(saved: dict[str, str], branch_ids: set[str]) -> dict[str, str]:
    """What a model may be shown: each saved fact re-checked, the rest dropped."""
    checked = ((k, check_preference(k, v, branch_ids)) for k, v in saved.items())
    return {k: v for k, v in checked if v is not None}


# ------------------------------------------------------------------- the after-turn step

_NEGATED = re.compile(r"\b(?:not|never|no|don't|dont|doesn't|won't)\b|n't\b", re.I)
_TIME = re.compile(
    r"\b(?:prefer|usually|always|mostly)\b([^.!?]{0,30}?)\b(morning|afternoon|evening|night)s?\b",
    re.I,
)
_BRANCH_CLAUSE = re.compile(
    r"\b(?:always|usually|normally|mostly)\s+(?:go|come|visit)\b[^.!?]*", re.I
)
_DOCTOR_STATED = re.compile(
    r"(?<![A-Za-z])((?:Dr\.?\s+)?[A-Z][a-z]{1,19}(?:\s[A-Z][a-z]{1,19})?)\s+is\s+my\s+"
    r"(?:usual|regular|preferred|favou?rite)\s+doctor\b"
)
_REMINDER = re.compile(r"\b(?:text|sms|message)\s+me\b[^.!?]{0,20}\breminders?\b", re.I)


def extract_preferences(message: str, branches: list[dict[str, str]]) -> dict[str, str]:
    """Candidate facts from the patient's own words. Each still goes through the filter."""
    found: dict[str, str] = {}
    for match in _TIME.finditer(message):
        before = message[max(0, match.start() - 20) : match.start()]
        if not _NEGATED.search(match.group(1)) and not _NEGATED.search(before):
            found["preferred_time_of_day"] = match.group(2).lower()
    clause = _BRANCH_CLAUSE.search(message)
    if clause and not _NEGATED.search(clause.group()):
        branch = _resolve_branch(clause.group().lower(), branches)
        if branch:
            found["preferred_branch"] = branch
    doctor = _DOCTOR_STATED.search(message)
    if doctor:
        found["preferred_doctor"] = doctor.group(1)
    if _REMINDER.search(message):
        found["reminder_channel"] = "sms"
    return found


def _resolve_branch(clause: str, branches: list[dict[str, str]]) -> str | None:
    number = re.search(r"branch\s*(\d+)", clause)
    for branch in branches:
        first_word = branch["name"].split()[0].lower()
        if first_word in clause or (number and branch["branch_id"] == f"branch-{number.group(1)}"):
            return branch["branch_id"]
    return None


def remember(backend: Any, session: Any, message: str, *, enabled: bool = True) -> list[str]:
    """Save what the filter accepts. Anonymous sessions and a switched-off deployment save
    nothing. Returns the keys written."""
    if not enabled or not session.authenticated:
        return []
    branches = backend.list_branches(session)["branches"]
    branch_ids = {b["branch_id"] for b in branches}
    written = []
    for key, value in extract_preferences(message, branches).items():
        clean = check_preference(key, value, branch_ids)
        if clean is not None:
            backend.set_preference(session.account_id, key, clean)
            written.append(key)
    return written
