"""FastAPI dependencies for staff, admin and privacy-officer routes.

``require_staff_session`` refuses a request with no staff session, an unknown token or an
expired session. ``require_roles`` adds the role check: role-based access on every route
(plan section 12).
"""

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request

from app.auth.deps import _bearer_token, _refuse
from app.auth.sessions import SessionExpired, Unauthenticated
from app.auth.staff_sessions import StaffSession, resolve_staff_session

__all__ = ["StaffSession", "require_roles", "require_staff_session"]


def require_staff_session(request: Request) -> StaffSession:
    token = _bearer_token(request)
    if token is None:
        raise _refuse("unauthenticated", "Please sign in to continue.")
    try:
        return resolve_staff_session(request.app.state.engine, token, request.app.state.clock.now())
    except SessionExpired:
        raise _refuse("session_expired", "Your session has ended. Please sign in again.") from None
    except Unauthenticated:
        raise _refuse("unauthenticated", "Please sign in to continue.") from None


def require_roles(*roles: str) -> Callable[..., StaffSession]:
    def dependency(
        session: Annotated[StaffSession, Depends(require_staff_session)],
    ) -> StaffSession:
        if session.role not in roles:
            raise HTTPException(
                status_code=403,
                detail={"code": "forbidden", "message": "Your role cannot do this."},
            )
        return session

    return dependency
