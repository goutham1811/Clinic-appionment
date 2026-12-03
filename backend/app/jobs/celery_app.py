"""Celery app. Redis is only the broker; every job's state lives in PostgreSQL."""

from celery import Celery

from app.bookings import expire_pending_actions
from app.clock import SystemClock
from app.config import Settings
from app.db import make_engine
from app.handoffs import close_silent_handoffs
from app.jobs.retention import run_retention
from app.notifications.sms import get_sms_provider
from app.reminders import send_due_reminders

settings = Settings()

celery_app = Celery("clinic", broker=settings.redis_url, backend=None)
celery_app.conf.timezone = "UTC"
celery_app.conf.beat_schedule = {
    "retention-daily": {"task": "clinic.retention", "schedule": 24 * 60 * 60.0},
    "handoff-autoclose": {"task": "clinic.handoff_autoclose", "schedule": 5 * 60.0},
    "pending-cleanup": {"task": "clinic.pending_cleanup", "schedule": 60.0},
    "send-reminders": {"task": "clinic.send_reminders", "schedule": 60.0},
}


@celery_app.task(name="clinic.retention")
def retention_task() -> dict[str, int | None]:
    engine = make_engine(Settings())
    try:
        return run_retention(engine, SystemClock().now())
    finally:
        engine.dispose()


@celery_app.task(name="clinic.handoff_autoclose")
def handoff_autoclose_task() -> int:
    """Close handoff tickets after 24 hours of patient silence (plan section 8.6, D32)."""
    settings = Settings()
    engine = make_engine(settings)
    try:
        return close_silent_handoffs(engine, SystemClock().now(), settings.handoff_auto_close_hours)
    finally:
        engine.dispose()


@celery_app.task(name="clinic.pending_cleanup")
def pending_cleanup_task() -> int:
    """Mark lapsed holds and staged requests as expired (plan section 6). Reads already ignore
    a lapsed row, so a late run loses nothing."""
    engine = make_engine(Settings())
    try:
        return expire_pending_actions(engine, SystemClock().now())
    finally:
        engine.dispose()


@celery_app.task(name="clinic.send_reminders")
def send_reminders_task() -> int:
    """Send the SMS reminders that have come due (plan section 9.9). The reminders are rows in
    PostgreSQL, so a restart of the worker or Redis loses none of them."""
    settings = Settings()
    engine = make_engine(settings)
    try:
        clock = SystemClock()
        return send_due_reminders(engine, get_sms_provider(settings, clock), clock.now())
    finally:
        engine.dispose()
