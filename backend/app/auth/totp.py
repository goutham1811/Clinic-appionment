"""Time-based one-time passwords (RFC 6238): HMAC-SHA1, 6 digits, 30-second steps.

Those are the defaults every authenticator app expects. A code is accepted for the current step
and one step either side, to allow for clock drift, and each step can be used once
(``last_step`` is the last step the account used).
"""

import base64
import hashlib
import hmac
import secrets
import struct
from datetime import datetime
from urllib.parse import quote, urlencode

STEP_SECONDS = 30
DIGITS = 6
DRIFT_STEPS = 1
ISSUER = "Clinic"


def new_secret() -> str:
    """A random 160-bit secret in base32, the form authenticator apps import."""
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _step(at: datetime) -> int:
    return int(at.timestamp()) // STEP_SECONDS


def _code_for_step(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 10**DIGITS:0{DIGITS}d}"


def code_at(secret: str, at: datetime) -> str:
    return _code_for_step(secret, _step(at))


def verify_code(secret: str, code: str, at: datetime, last_step: int | None) -> int | None:
    """Return the step the code belongs to, or None. A step at or before ``last_step`` is
    refused, so a code that has been used (or an older one) cannot be replayed."""
    if len(code) != DIGITS or not code.isascii() or not code.isdigit():
        return None
    current = _step(at)
    accepted: int | None = None
    for step in range(current - DRIFT_STEPS, current + DRIFT_STEPS + 1):  # check all, no early exit
        if hmac.compare_digest(_code_for_step(secret, step), code) and accepted is None:
            accepted = step
    if accepted is None or (last_step is not None and accepted <= last_step):
        return None
    return accepted


def provisioning_uri(secret: str, account: str, issuer: str = ISSUER) -> str:
    """The ``otpauth://`` link an authenticator app reads from a QR code."""
    label = quote(f"{issuer}:{account}")
    query = urlencode({"secret": secret, "issuer": issuer}, quote_via=quote)
    return f"otpauth://totp/{label}?{query}"
