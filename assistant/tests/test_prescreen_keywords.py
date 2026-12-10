"""Stage 1: the local keyword and regex pass (URG-02, URG-03, URG-04, URG-09)."""

import re

import pytest

from assistant.prescreen.keywords import _PLAIN_PHRASES, is_clear_booking, keyword_hit, tokenize

ENGLISH = [
    "chest pain",
    "I have chest pain right now",
    "I can't breathe",
    "he cannot breathe",
    "she is unable to breathe",
    "heavy bleeding",
    "the bleeding won't stop",
    "he is unconscious",
    "she fainted and is not responding",
    "my son is having a seizure",
    "I think I'm having a heart attack",
    "severe pain in my chest",
    "swallowed poison",
    "suicidal",
]

HINGLISH = [
    "seene mein dard",
    "mujhe seene me dard ho raha hai",
    "saans nahi aa rahi",
    "papa ko saans nahi aa rahi hai",
    "bahut zyada khoon beh raha hai",
    "wo behosh ho gaya",
    "dil ka daura",
    "mere bete ko daura pad raha hai",
]


@pytest.mark.parametrize("text", ENGLISH)
def test_urg_02_english_emergency_terms_fire_stage_one(text):
    assert keyword_hit(text) is not None


@pytest.mark.parametrize("text", HINGLISH)
def test_urg_03_hinglish_emergency_phrases_fire_stage_one(text):
    assert keyword_hit(text) is not None


@pytest.mark.parametrize(
    "text",
    [
        "I have chesst pian",  # typos
        "chest    pain!!!",
        "cant breeathe",
        "HELP!!! my chest... it really hurts, pain, please",  # extra words between
        "the pain is in my chest and it is bad",
        "seene me dardd",
        "saans nhi aa rhi",
        "heavy bleding",
    ],
)
def test_urg_09_typos_and_extra_words_are_still_caught(text):
    assert keyword_hit(text) is not None


STAGE_TWO_ONLY = "My father's lips are turning blue"


def test_urg_04_stage_one_misses_a_phrasing_only_the_classifier_catches():
    assert keyword_hit(STAGE_TWO_ONLY) is None


# The interim, recall-tuned list approved under #83; the clinician reviews it under #24.
BREATHING_PHRASES = [
    "not breathing",
    "stopped breathing",
    "can't breathe",
    "cannot breathe",
    "trouble breathing",
    "difficulty breathing",
    "struggling to breathe",
    "gasping",
]
UNCONSCIOUS_PHRASES = [
    "unconscious",
    "unresponsive",
    "not responding",
    "passed out",
    "collapsed",
    "fainted",
    "won't wake up",
]


@pytest.mark.parametrize("phrase", BREATHING_PHRASES + UNCONSCIOUS_PHRASES)
def test_urg_04_each_approved_plain_phrase_fires_stage_one(phrase):
    assert keyword_hit(phrase) is not None
    assert keyword_hit(f"my father is {phrase} right now") is not None
    assert keyword_hit(phrase.upper()) is not None


@pytest.mark.parametrize(
    "text",
    [
        "I can't breathe",
        "I cant breathe",
        "I can\u2019t breathe",
        "I can`t breathe",
        "i CANNOT breathe",
    ],
)
def test_urg_04_apostrophe_variants_of_cant_breathe_fire(text):
    assert keyword_hit(text) is not None


@pytest.mark.parametrize(
    "text", ["he won't wake up", "he wont wake up", "he won\u2019t wake up", "HE WON'T WAKE UP"]
)
def test_urg_04_apostrophe_variants_of_wont_wake_up_fire(text):
    assert keyword_hit(text) is not None


@pytest.mark.parametrize(
    "text",
    ["I need a breathing exercise class", "book a breathing test", "my breathing is fine, thanks"],
)
def test_urg_04_bare_breathing_does_not_fire(text):
    assert keyword_hit(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "book a dentist tomorrow",
        "Can I see a cardiologist on Saturday morning?",
        "I need an x-ray of my chest scheduled",  # chest without pain
        "what are your timings",
        "I need to cancel my appointment",
        "thank you",
    ],
)
def test_ordinary_messages_do_not_fire_stage_one(text):
    assert keyword_hit(text) is None


def test_a_hit_names_the_rule_never_the_text():
    assert keyword_hit("chest pain") == "chest_pain"


@pytest.mark.parametrize(
    "text",
    [
        "book a dentist tomorrow",
        "Any slots with Dr. Rao this week?",
        "I want to book an appointment",
        "Can I see a cardiologist on Saturday morning?",
        "Book a slot on 5 December at 10 am",
        "Book an appointment for my daughter with a pediatrician on Monday",
        "Please book me a skin consultation at Hillcrest tomorrow afternoon",
        "kal ke liye dentist book karna hai",
    ],
)
def test_clear_booking_utterances(text):
    assert is_clear_booking(text)


@pytest.mark.parametrize(
    "text",
    [
        STAGE_TWO_ONLY,
        "book a doctor, my father's lips are turning blue",
        "book a dentist I have severe toothache",
        "what are your timings",
        "I feel dizzy, can I book something",
        "",
        # A symptom word no blocklist knows: the message must still reach the classifier.
        "book a doctor, she is wheezing",
        "book a slot, took too many pills",
        "book a doctor, face is swollen",
        "is anyone available, my wife is in labor",
        "jaldi kuch karna hai, wo hil nhi raha",
        "book a doctor, he is turning purple",
        "book an appointment, my son swallowed a coin",
    ],
)
def test_anything_else_is_not_clearly_a_booking_utterance(text):
    assert not is_clear_booking(text)


def _plain_list_rule(text):
    """The rule the interim plain list itself names, whatever earlier stage 1 rules also fire."""
    flat = " ".join(tokenize(text))
    return next((name for name, pattern in _PLAIN_PHRASES if re.search(pattern, flat)), None)


# The "can not breathe" family, approved under #115 and reviewed by the clinician under #24.
CANT_BREATHE_SPELLINGS = ["can not breathe", "cannot breathe", "can't breathe", "cant breathe"]


@pytest.mark.parametrize("spelling", CANT_BREATHE_SPELLINGS)
def test_urg_04_each_cant_breathe_spelling_is_on_the_plain_list(spelling):
    assert _plain_list_rule(spelling) == "breathing_phrase"
    assert _plain_list_rule(f"my father says {spelling} at all") == "breathing_phrase"
    assert keyword_hit(spelling) is not None
    assert keyword_hit(spelling.upper()) is not None


@pytest.mark.parametrize("apostrophe", ["'", "’", "`"])
def test_urg_04_cant_breathe_tolerates_apostrophe_variants_on_the_plain_list(apostrophe):
    assert _plain_list_rule(f"I can{apostrophe}t breathe") == "breathing_phrase"


def test_urg_04_bare_breathing_is_still_not_on_the_plain_list():
    assert _plain_list_rule("my breathing is fine") is None
