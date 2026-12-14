"""English-only replies (plan 8.1, D25): a non-English message is answered in English, with a
one-line note the first time and a safe fallback when the assistant cannot follow it.

Detection is deliberately crude and server-side (the shared prompt only says to reply in English):
any letter outside the Latin script, or two or more common romanised Hindi words. A false
positive costs one polite sentence; a miss costs nothing, as the model still answers in English.
"""

from __future__ import annotations

import re

ENGLISH_ONLY_NOTE = "I can only reply in English for now, so I will do my best."
LANGUAGE_FALLBACK = (
    "If you would rather speak with someone, the branch team can help in your language."
)
LANGUAGE_FALLBACK_PHONE = " You can also call the branch on {phone}."

# Words that are Hindi and not English; short ambiguous ones ("hi", "to", "me", "do") are left out.
_ROMANISED_HINDI = frozenset(
    "kal aaj ka ki ke ko karo kar kijiye kya hai hain nahi nahin mujhe mera meri hum aap "
    "chahiye chahta chahti haan nhi kitni kitna kab kaise kahan batao bataiye dijiye "
    "abhi lekin aur par se mein".split()
)
_WORD = re.compile(r"[a-z]+")


def is_non_english(message: str) -> bool:
    if any(ch.isalpha() and ord(ch) > 0x24F for ch in message):
        return True
    return sum(w in _ROMANISED_HINDI for w in _WORD.findall(message.lower())) >= 2
