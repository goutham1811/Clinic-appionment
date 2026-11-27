from fastapi import APIRouter, Request, Response
from sqlalchemy import text

router = APIRouter()


@router.get("/health")
def health(request: Request, response: Response) -> dict[str, str]:
    state = request.app.state
    result = {"status": "ok", "database": "ok", "redis": "ok"}
    try:
        with state.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        result["database"] = "down"
    try:
        state.redis.ping()
    except Exception:
        # Redis is a disposable cache: report it, but the backend can still serve from Postgres.
        result["redis"] = "down"
    if result["database"] != "ok":
        result["status"] = "down"
        response.status_code = 503
    elif result["redis"] != "ok":
        result["status"] = "degraded"
    return result
