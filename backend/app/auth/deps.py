"""FastAPI dependencies for patient routes.

Every scheduling route depends on ``require_patient``. A request with no session, an unknown
token or an expired session is refused, so an anonymous caller never reaches a scheduling
action (plan section 7.1, D6).
"""

from fastapi import HTTPException, Request

from app.auth.sessions import PatientSession, SessionExpired, Unauthenticated, resolve_session

__all__ = ["PatientSession", "require_patient"]


def _refuse(code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=401,
        detail={"code": code, "message": message},
        headers={"WWW-Authenticate": "Bearer"},
    )


def _bearer_token(request: Request) -> str | None:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def require_patient(request: Request) -> PatientSession:
    token = _bearer_token(request)
    if token is None:
        raise _refuse("unauthenticated", "Please verify your phone number to continue.")
    try:
        return resolve_session(request.app.state.engine, token, request.app.state.clock.now())
    except SessionExpired:
        raise _refuse("session_expired", "Your session has ended. Please verify again.") from None
    except Unauthenticated:
        raise _refuse("unauthenticated", "Please verify your phone number to continue.") from None
