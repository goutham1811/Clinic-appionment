"""The catalog of SMS messages. DLT only allows pre-approved templates, so every message the
system sends is built here from a template key and its variables.

``render`` returns a ``str`` with exactly the text the callers used to build themselves, so
``SmsProvider.send(to, body)`` and the fake provider are unchanged. The returned ``TemplatedText``
also carries the template key and variables, which the MSG91 adapter sends with the DLT id
(from the environment, see ``Settings.msg91_template_ids``). Text is never matched to a template.
"""

CATALOG: dict[str, str] = {
    "login_otp": "Your clinic verification code is {code}. It expires in {minutes} minutes.",
    "staff_readback_otp": (
        "Your clinic verification code is {code}. Read it to the front desk. "
        "It expires in {minutes} minutes."
    ),
    "booking_confirmation": "Your appointment with {doctor} is confirmed for {when}.",
    "reminder_24h": "Reminder: your appointment with {doctor} is on {when}.",
    "handoff_nudge": "You have a reply from the clinic. Open the chat to see it: {link}",
    "urgent_alert": (
        "Urgent: a patient message at {branch} needs staff attention now. Open the staff inbox."
    ),
    "staff_cancelled": (
        "Your appointment with {doctor} on {when} was cancelled by the clinic. "
        "Please contact the clinic or use the chat to book another time."
    ),
    "waitlist_offer": (
        "A time has opened with {doctor} at {branch} on {when}. "
        "Open the chat to book it before someone else does."
    ),
    "staff_moved": "The clinic moved your appointment. It is now with {doctor} on {when}.",
}


class TemplatedText(str):
    template_key: str
    variables: dict[str, str]


def render(key: str, **variables: object) -> TemplatedText:
    values = {name: str(value) for name, value in variables.items()}
    text = TemplatedText(CATALOG[key].format(**values))
    text.template_key = key
    text.variables = values
    return text
