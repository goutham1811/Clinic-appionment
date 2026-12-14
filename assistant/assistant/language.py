"""English-only replies (plan 8.1, D25): a non-English message is answered in English, with a
one-line note the first time and a safe fallback when the assistant cannot follow it.

Detection is deliberately crude and server-side (the shared prompt only says to reply in English):
any letter outside the Latin script, a Spanish/French/Portuguese character or word, one strong
romanised Hindi word, or two weak ones. A false
positive costs one polite sentence; a miss costs nothing, as the model still answers in English.
"""

from __future__ import annotations

import re
import unicodedata

ENGLISH_ONLY_NOTE = "I can only reply in English for now, so I will do my best."
LANGUAGE_FALLBACK = (
    "If you would rather speak with someone, the branch team can help in your language."
)
LANGUAGE_FALLBACK_PHONE = " You can also call the branch on {phone}."

# Romanised Hindi. A STRONG word is not an English word, so one is enough ("fees kitni?").
# A WEAK word is short and could be an abbreviation or a name, so two are needed. Real English
# words and abbreviations ("par", "hum", "se") are left out; so are "hi", "to", "me", "do".
_HINDI_STRONG = frozenset(
    "kardo karo kijiye kya nahi nahin nhi mujhe mera meri chahiye chahta chahti haan kitni "
    "kitna kab kaise kahan batao bataiye dijiye lekin abhi karna".split()
)
_HINDI_WEAK = frozenset("kal aaj ka ki ke ko kar hai hain aap mein aur".split())

# Spanish, French and Portuguese: characters that never appear in plain English, and a few
# words that are not English. Accents alone ("cafe", "resume") do not count.
_ROMANCE_CHARS = frozenset("\u00bf\u00a1\u00f1\u00e3\u00f5\u00e7\u0153")  # ¿ ¡ ñ ã õ ç œ
_ROMANCE_WORDS = frozenset(
    "hola gracias quiero quisiera necesito puedo cita cancelar bonjour bonsoir merci annuler "
    "voudrais veux vous obrigado obrigada preciso marcar agendar".split()
)
_WORD = re.compile(r"[^\W\d_]+")


def is_non_english(message: str) -> bool:
    message = unicodedata.normalize("NFC", message)  # so a decomposed n + ~ is still ñ
    if any(ch.isalpha() and ord(ch) > 0x24F for ch in message):
        return True
    lowered = message.lower()
    if any(ch in _ROMANCE_CHARS for ch in lowered):
        return True
    words = _WORD.findall(lowered)
    if any(w in _HINDI_STRONG or w in _ROMANCE_WORDS for w in words):
        return True
    return len(_HINDI_WEAK.intersection(words)) >= 2  # distinct words, so "kal kal" is not two
