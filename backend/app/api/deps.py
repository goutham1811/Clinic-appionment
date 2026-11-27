from collections.abc import Iterator

from fastapi import HTTPException, Request
from sqlalchemy import Connection

from app.catalog import NotFoundError


def db_conn(request: Request) -> Iterator[Connection]:
    """One read connection per request; nothing is committed, the connection is released."""
    with request.app.state.engine.connect() as conn:
        yield conn


def not_found(error: NotFoundError) -> HTTPException:
    return HTTPException(status_code=404, detail=f"Not found: {error}")
