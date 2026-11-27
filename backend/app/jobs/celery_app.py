"""Celery app. Redis is only the broker; every job's state lives in PostgreSQL."""

from celery import Celery

from app.clock import SystemClock
from app.config import Settings
from app.db import make_engine
from app.jobs.retention import run_retention

settings = Settings()

celery_app = Celery("clinic", broker=settings.redis_url, backend=None)
celery_app.conf.timezone = "UTC"
celery_app.conf.beat_schedule = {
    "retention-daily": {"task": "clinic.retention", "schedule": 24 * 60 * 60.0},
}


@celery_app.task(name="clinic.retention")
def retention_task() -> dict[str, int | None]:
    engine = make_engine(Settings())
    try:
        return run_retention(engine, SystemClock().now())
    finally:
        engine.dispose()
