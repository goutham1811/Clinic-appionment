"""The session a request belongs to.

Slot tokens are bound to a session id (plan section 8.5, gate 1). Patient login (OTP and the
server-side session store) is its own slice; until it lands the session id arrives in the
``X-Session-Id`` header, and it carries no identity: it names a session, never a patient. The
login slice replaces ``current_session`` so the id comes from the server-issued session and the
account is attached; callers of this dependency do not change.
"""

import re
from dataclasses import dataclass
from typing import Annotated

from fastapi import Header, HTTPException

SESSION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


@dataclass(frozen=True)
class Session:
    id: str


def current_session(x_session_id: Annotated[str | None, Header()] = None) -> Session:
    if x_session_id is None or not SESSION_ID_PATTERN.match(x_session_id):
        raise HTTPException(status_code=401, detail="A session is required")
    return Session(id=x_session_id)
