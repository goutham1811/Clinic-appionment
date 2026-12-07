"""Names and phone numbers stay out of the model (plan 8.5 gate 19, section 12, D28).

Every string that goes to a model passes through ``Redactor``: the patient's message, tool
results, specialist output and the brief. The known names of the signed-in account and its
profiles come from the backend (``private_terms``) and are swapped for their labels, so the
model sees "Profile 2 (child)", never the real name. Phones and emails are removed by shape. A
name a patient types about someone else is only caught best-effort ("my name is ..."); the
privacy notice says typed text may reach the AI provider.

Dates, slot tokens and IDs are left alone: a phone needs seven digits that are not part of a
word, a dashed token or a date (2026-12-05, 05-12-2026, 05.12.2026).
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Iterable
from typing import Any

NAME_PLACEHOLDER = "[name]"
PHONE_PLACEHOLDER = "[phone]"
EMAIL_PLACEHOLDER = "[email]"

_PHONE = re.compile(r"(?<![\w-])\+?\d[\d ()\-.]{5,}\d(?![\w-])")
_DATE = re.compile(r"(?<!\d)(?:\d{4}-\d{2}-\d{2}|\d{1,2}[-.]\d{1,2}[-.]\d{4})(?![-.]?\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_INTRO = re.compile(
    r"(?i:my name is|my name's|name is|call me|myself)\s+"
    r"([A-Z][A-Za-z'’-]+(?:\s+[A-Z][A-Za-z'’-]+){0,2})"
)
MIN_PHONE_DIGITS = 7
MIN_NAME_PART = 3


def _phone(match: re.Match[str]) -> str:
    text = match.group()
    without_dates = _DATE.sub("", text)  # a date range is not a phone number
    if sum(c.isdigit() for c in without_dates) < MIN_PHONE_DIGITS:
        return text
    return PHONE_PLACEHOLDER


class Redactor:
    """``terms`` is (real name, replacement) pairs, e.g. ("Kiran Verma", "Profile 2 (child)")."""

    def __init__(self, terms: Iterable[tuple[str, str]] = ()):
        replacements: dict[str, str] = {}
        for name, replacement in terms:
            replacements[name.lower()] = replacement
            for part in name.split():
                if len(part) >= MIN_NAME_PART:
                    key = part.lower()
                    # A part shared by two people is not told apart: it gets the neutral word.
                    replacements[key] = (
                        NAME_PLACEHOLDER if replacements.get(key, replacement) != replacement
                        else replacement
                    )  # fmt: skip
        self._replacements = replacements
        words = sorted(replacements, key=len, reverse=True)
        self._known = (
            re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in words) + r")(?!\w)", re.I)
            if words
            else None
        )

    def text(self, value: str) -> str:
        if self._known is not None:
            value = self._known.sub(lambda m: self._replacements[m.group().lower()], value)
        value = _EMAIL.sub(EMAIL_PLACEHOLDER, value)
        value = _PHONE.sub(_phone, value)
        return _INTRO.sub(lambda m: m.group().replace(m.group(1), NAME_PLACEHOLDER), value)

    def data(self, value: Any) -> Any:
        """Strings inside nested lists and dicts; anything else is returned as it is."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.data(v) for v in value]
        if isinstance(value, dict):
            return {k: self.data(v) for k, v in value.items()}
        return value


def redact_request(request: Any, redactor: Redactor) -> Any:
    """A copy of a model request with every message cleaned. System prompt and tool schemas are
    static text, so they are left as they are."""
    return dataclasses.replace(request, messages=redactor.data(request.messages))
