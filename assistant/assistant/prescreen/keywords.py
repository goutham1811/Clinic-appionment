"""Stage 1 of the urgent pre-screen: a local keyword and regex pass (plan 8.2, D8).

It runs on every message, needs no network and never depends on the classifier. It is tuned for
recall over precision: English plus common Hinglish emergency terms, tolerant of typos and extra
words between the key words. A false positive costs the patient one emergency card, a miss costs
far more, so ambiguous cases fire.

A hit names the rule that fired (``chest_pain``), never the matched text, so a hit is safe to
log. This module also decides whether a message is *clearly* a booking utterance, which is the
only kind of message that skips stage 2.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

_APOSTROPHES = re.compile(r"['’`]")
_NON_WORD = re.compile(r"[^a-z0-9]+")


def tokenize(text: str) -> list[str]:
    """Lowercase words with apostrophes dropped ("can't" becomes "cant") and punctuation split."""
    return _NON_WORD.sub(" ", _APOSTROPHES.sub("", text.lower())).split()


def _squeeze(word: str) -> str:
    """Collapse doubled letters, so "chesst", "bleding" and "breeathe" meet their spellings."""
    return re.sub(r"(.)\1+", r"\1", word)


@lru_cache(maxsize=4096)
def _distance(a: str, b: str) -> int:
    """Optimal string alignment distance: edits and swapped neighbours ("pian") cost 1."""
    rows = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        rows[i][0] = i
    for j in range(len(b) + 1):
        rows[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            rows[i][j] = min(rows[i - 1][j] + 1, rows[i][j - 1] + 1, rows[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                rows[i][j] = min(rows[i][j], rows[i - 2][j - 2] + 1)
    return rows[len(a)][len(b)]


def _is_swap(a: str, b: str) -> bool:
    return len(a) == len(b) and _distance(a, b) == 1 and sorted(a) == sorted(b)


@dataclass(frozen=True)
class Words:
    """A concept: the words that spell it. ``strict`` allows no substitutions in short words."""

    words: tuple[str, ...]

    def matches(self, token: str, *, strict: bool = False) -> bool:
        squeezed = _squeeze(token)
        for word in self.words:
            target = _squeeze(word)
            if squeezed == target:
                return True
            if abs(len(squeezed) - len(target)) > 2:
                continue  # too different in length to be a typo of this word
            if strict or len(target) <= 4:
                # Short words: only a swapped pair ("pian") is a typo, so "main" is not "pain".
                if len(target) >= 4 and _is_swap(squeezed, target):
                    return True
                if strict and len(target) >= 7 and _distance(squeezed, target) <= 1:
                    return True
            elif _distance(squeezed, target) <= (1 if len(target) <= 7 else 2):
                return True
        return False


def words(*spelled: str) -> Words:
    return Words(spelled)


CHEST = words("chest", "seene", "seena", "heart", "dil", "sine")
PAIN = words(
    "pain", "pains", "dard", "hurt", "hurts", "hurting", "ache", "aches", "aching", "tight",
    "tightness", "pressure", "burning", "jalan", "bhaari", "heavy",
)  # fmt: skip
SEVERE_ADJECTIVE = words(
    "severe", "severely", "unbearable", "extreme", "excruciating", "terrible", "intense",
    "tez", "asahya", "bahut", "zyada",
)  # fmt: skip
BREATHE = words("breathe", "breath", "breathless", "breathlessness")
SAANS = words("saans", "sans")
CANT = words("cant", "cannot", "unable", "couldnt", "wont", "cudnt")
NEGATION = words("not", "no", "nahi", "nhi", "nai", "na", "never", "cant", "cannot", "wont",
                 "unable", "couldnt", "doesnt", "isnt", "dont")  # fmt: skip
DIFFICULT = words(
    "difficulty", "trouble", "hard", "struggling", "gasping", "dikkat", "takleef", "problem",
    "phool", "phoolna", "ruk", "rukna", "atak", "band", "ghut",
)  # fmt: skip
BLEED = words("bleed", "bleeds", "bleeding", "bled", "khoon", "khun")
BLEED_SEVERITY = words(
    "heavy", "heavily", "severe", "severely", "profuse", "profusely", "lot", "excessive",
    "excessively", "uncontrolled", "bahut", "zyada", "jyada", "beh", "bah", "behna", "nonstop",
)  # fmt: skip
STOP = words("stop", "stopping", "stops", "ruk", "rukta", "rukna", "band", "thum", "thamna")
BLOOD_OUT = words("vomiting", "vomit", "vomited", "coughing", "cough", "spitting", "ulti", "ulte")
BLOOD = words("blood", "khoon", "khun")
HEART = words("heart", "cardiac", "dil")
ATTACK = words("attack", "arrest", "failure", "daura", "dora")
CONSCIOUSNESS_LOSS = words(
    "unconscious", "unresponsive", "behosh", "behoshi", "collapsed", "fainted", "fainting",
    "seizure", "seizures", "convulsion", "convulsions", "convulsing", "mirgi", "daura",
    "stroke", "paralysis", "paralyzed", "paralysed", "lakwa", "choking", "choked", "suffocating",
    "suffocation", "overdose", "overdosed", "poison", "poisoned", "poisoning", "zeher", "zehar",
    "suicide", "suicidal", "khudkushi",
)  # fmt: skip
TOXIC = words("bleach", "acid", "kerosene", "phenyl", "pesticide", "harpic", "detergent")
SWALLOW = words("drank", "drink", "swallowed", "swallow", "ate", "kha", "khaya", "peeya", "pee")
RESPONDING = words("responding", "respond", "responds", "waking", "wake")

# Phrases matched on the normalised text, where order and adjacency carry the meaning.
_PHRASES = (
    ("short_of_breath", r"\b(short(ness)? of breath|out of breath|gasping for (air|breath))\b"),
    ("not_responding", r"\b(not|isnt|wont|nahi|nhi) (responding|waking|wake|respond)\b"),
    ("passed_out", r"\bpassed out\b"),
    ("heart_attack", r"\b(heart|cardiac) (attack|arrest)\b|\bdil ka daura\b"),
    (
        "self_harm",
        r"\b(kill (myself|my self)|end my life|end it all|want to die|take my own life)\b",
    ),
    ("self_harm", r"\b(jaan se marna|jaan dena|marna chahta|marna chahti|mar jaana|mar jana)\b"),
    ("suffocating", r"\bdam ghut"),
)


# The interim plain-phrase list (issue #83, plan D8). It is exactly the approved phrases and is
# reviewed and extended by the clinician under #24, Hinglish included. ``tokenize`` has already
# dropped apostrophes, so "can't", "cant" and "can’t" all arrive here as "cant"; "can not" is
# listed as its own spelling (#115). Bare "breathing" is deliberately not a trigger.
_PLAIN_PHRASES = (
    (
        "breathing_phrase",
        r"\b(not breathing|stopped breathing|(cant|cannot|can not) breathe|trouble breathing"
        r"|difficulty breathing|struggling to breathe|gasping)\b",
    ),
    (
        "unconscious_phrase",
        r"\b(unconscious|unresponsive|not responding|passed out|collapsed|fainted"
        r"|wont wake up)\b",
    ),
)


def _positions(tokens: list[str], concept: Words, *, strict: bool = False) -> list[int]:
    return [i for i, token in enumerate(tokens) if concept.matches(token, strict=strict)]


def _near(tokens: list[str], first: Words, second: Words, window: int, *, ordered: bool = False):
    """True when a word of each concept sits within ``window`` tokens of the other."""
    a = _positions(tokens, first)
    b = _positions(tokens, second)
    for i in a:
        for j in b:
            if i == j:
                continue
            if ordered and not 0 < j - i <= window:
                continue
            if not ordered and abs(i - j) > window:
                continue
            return True
    return False


def keyword_hit(text: str) -> str | None:
    """The name of the first stage 1 rule the message trips, or None."""
    tokens = tokenize(text)
    flat = " ".join(tokens)
    for name, pattern in _PHRASES:
        if re.search(pattern, flat):
            return name
    if _near(tokens, CHEST, PAIN, 6):
        return "chest_pain"
    if _near(tokens, SEVERE_ADJECTIVE, PAIN, 3):
        return "severe_pain"
    if _near(tokens, CANT, BREATHE, 3, ordered=True) or _near(
        tokens, NEGATION, BREATHE, 3, ordered=True
    ):
        return "cannot_breathe"
    if _near(tokens, DIFFICULT, BREATHE, 4) or _near(tokens, SAANS, DIFFICULT, 4):
        return "difficulty_breathing"
    if _near(tokens, SAANS, NEGATION, 4):
        return "no_breath_hinglish"
    if _near(tokens, BLEED, BLEED_SEVERITY, 6) or (
        _near(tokens, BLEED, NEGATION, 3) and _near(tokens, BLEED, STOP, 4)
    ):
        return "heavy_bleeding"
    if _near(tokens, BLOOD_OUT, BLOOD, 4):
        return "blood_from_body"
    if _near(tokens, HEART, ATTACK, 2):
        return "heart_attack"
    if _near(tokens, NEGATION, RESPONDING, 2, ordered=True):
        return "not_responding"
    if _near(tokens, SWALLOW, TOXIC, 4):
        return "swallowed_toxic"
    if any(CONSCIOUSNESS_LOSS.matches(token, strict=True) for token in tokens):
        return "critical_condition"
    for name, pattern in _PLAIN_PHRASES:
        if re.search(pattern, flat):
            return name
    return None


# ------------------------------------------------------------ clearly a booking utterance

_BOOKING_CUES = re.compile(
    r"\b(book|booking|booked|appointment|appointments|schedule|slot|slots|available|"
    r"availability|reserve|see (a|an|the|dr))\b"
)
_MAX_BOOKING_WORDS = 12
# The only words a clearly-booking message may contain. This is an allowlist on purpose: a
# blocklist of symptom words always misses one, and a miss skips the classifier. Any token not
# listed here (a symptom, a name for someone's condition, anything unknown) sends the message to
# stage 2. The one exception is the word right after "dr", which is a doctor's name.
_SCHEDULING_WORDS = frozenset(
    """
    book booking booked appointment appointments schedule slot slots available availability
    reserve see consult consultation visit checkup check up
    i me my we us our you your to a an the for with on at in of this that next any some anyone
    is are am there can could would will may want need like wish please pls hi hello hey thanks
    thank also and or if it one same new first earliest soonest possible another other here
    after before by around between from till until
    today tomorrow tonight morning afternoon evening night noon weekend week day days month
    am pm oclock hour st nd rd th
    monday tuesday wednesday thursday friday saturday sunday
    january february march april may june july august september october november december
    dr doctor doctors physician specialist dentist dental clinic branch riverside hillcrest
    general medicine pediatrics pediatrician gynecology gynecologist orthopedics orthopedic
    dermatology dermatologist skin cardiology cardiologist ent ophthalmology ophthalmologist
    eye dentistry neurology neurologist
    self myself son daughter wife husband father mother child kid parents dad mom brother sister
    karna karni hai hain kal aaj parso subah shaam dopahar raat mujhe humein chahiye ke ki ka
    liye ek se mein me par pe kijiye kar do dijiye dena batao
    """.split()
)


def is_clear_booking(text: str) -> bool:
    """A short message that asks to book and says nothing but scheduling.

    Only these skip stage 2 (plan 8.2). The test fails toward screening: the message must match
    a booking cue and every token must be a known scheduling word, a number or a doctor's name.
    Anything unrecognised goes to the classifier.
    """
    tokens = tokenize(text)
    if not tokens or len(tokens) > _MAX_BOOKING_WORDS:
        return False
    for i, token in enumerate(tokens):
        if token in _SCHEDULING_WORDS or token.isdigit() or (i > 0 and tokens[i - 1] == "dr"):
            continue
        return False
    return _BOOKING_CUES.search(" ".join(tokens)) is not None
