"""Signed slot tokens: the provenance record for an offered time (plan sections 7 and 8.5).

``get_availability`` issues one token per open time. ``hold_slot`` and ``request_reschedule``
(later slices) accept nothing else, so a time that availability never offered cannot be held.
A token is HMAC-signed, bound to the session it was issued to (only a hash of the session id
travels in it) and short-lived (the ``slot_token_minutes`` policy, 10 minutes by default).

Format: ``base64url(json payload) "." base64url(HMAC-SHA256 signature)``.
"""

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta


class InvalidSlotToken(Exception):
    """The token is malformed, tampered with, expired or belongs to another session."""


@dataclass(frozen=True)
class SlotClaims:
    """The time a token stands for. ``end_at`` is the end of the appointment, without buffer."""

    branch_id: int
    doctor_id: int
    service_id: int
    start_at: datetime
    end_at: datetime


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _sign(secret: str, payload: str) -> str:
    return _b64(hmac.new(secret.encode(), payload.encode("ascii"), hashlib.sha256).digest())


def _session_tag(secret: str, session_id: str) -> str:
    """A keyed hash of the session id, so the token never carries the id itself."""
    return hmac.new(secret.encode(), b"session:" + session_id.encode(), hashlib.sha256).hexdigest()[
        :32
    ]


def issue_slot_token(
    secret: str, session_id: str, claims: SlotClaims, *, now: datetime, ttl: timedelta
) -> str:
    payload = {
        "b": claims.branch_id,
        "d": claims.doctor_id,
        "s": claims.service_id,
        "st": int(claims.start_at.timestamp()),
        "en": int(claims.end_at.timestamp()),
        "sid": _session_tag(secret, session_id),
        "exp": int((now + ttl).timestamp()),
    }
    body = _b64(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    return f"{body}.{_sign(secret, body)}"


def verify_slot_token(secret: str, session_id: str, token: str, *, now: datetime) -> SlotClaims:
    """Return the slot the token stands for, or raise ``InvalidSlotToken``."""
    parts = token.split(".") if isinstance(token, str) and token.isascii() else []
    if len(parts) != 2:
        raise InvalidSlotToken("malformed token")
    body, signature = parts
    if not hmac.compare_digest(signature, _sign(secret, body)):
        raise InvalidSlotToken("bad signature")
    try:
        payload = json.loads(_unb64(body))
        expires = int(payload["exp"])
        tag = payload["sid"]
        claims = SlotClaims(
            branch_id=int(payload["b"]),
            doctor_id=int(payload["d"]),
            service_id=int(payload["s"]),
            start_at=datetime.fromtimestamp(int(payload["st"]), UTC),
            end_at=datetime.fromtimestamp(int(payload["en"]), UTC),
        )
    except (ValueError, KeyError, TypeError):
        raise InvalidSlotToken("malformed token") from None
    if not hmac.compare_digest(str(tag), _session_tag(secret, session_id)):
        raise InvalidSlotToken("token belongs to another session")
    if now.timestamp() >= expires:
        raise InvalidSlotToken("token expired")
    return claims
