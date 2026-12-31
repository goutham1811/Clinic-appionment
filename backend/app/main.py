from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from assistant.prescreen.storage import FallbackStorage
from fastapi import FastAPI

from app.anonymous_caps import AnonymousCaps
from app.api import (
    account_privacy,
    admin,
    agent_rollout,
    appointments,
    assistant,
    auth,
    availability,
    bookings,
    catalog,
    changes,
    handoffs,
    health,
    privacy,
    profiles,
    staff_accounts,
    staff_auth,
    staff_schedule,
    waitlist,
)
from app.auth.otp import OtpService
from app.auth.staff import StaffAuthService
from app.cache import make_redis
from app.clock import Clock, SystemClock
from app.config import Settings, model_api_key
from app.db import make_engine
from app.dev_routes import dev_routes_enabled, register_dev_routes
from app.metrics import Metrics
from app.monitoring import Monitor, Thresholds
from app.notifications.email import EmailProvider, get_email_provider
from app.notifications.sms import SmsProvider, get_sms_provider
from app.prescreen_storage import SharedPrescreenStorage, make_prescreen_redis
from app.rollout_store import PgRolloutStore, RolloutControl
from app.staff_accounts import StaffAccountService


def create_app(
    settings: Settings | None = None,
    clock: Clock | None = None,
    sms: SmsProvider | None = None,
    email: EmailProvider | None = None,
    assistant_model: Any = None,
    assistant_classifier: Any = None,
    monitor_thresholds: Thresholds | None = None,
) -> FastAPI:
    """Build the app. Tests pass a fake clock and the fake SMS and email providers."""
    settings = settings or Settings()
    clock = clock or SystemClock()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        app.state.engine.dispose()
        app.state.redis.close()

    app = FastAPI(title="Clinic backend", lifespan=lifespan)
    app.state.settings = settings
    app.state.clock = clock
    app.state.sms = sms or get_sms_provider(settings, clock)
    app.state.engine = make_engine(settings)
    app.state.redis = make_redis(settings)
    app.state.email = email or get_email_provider(settings, clock)
    app.state.metrics = Metrics(now=clock.now)
    app.state.monitor = Monitor(
        app.state.engine, app.state.metrics, clock.now, thresholds=monitor_thresholds
    )
    app.state.rollout = None  # per-agent versions and the kill switch; set with the model
    # The control surface works whether or not a model is wired: its state is in PostgreSQL.
    app.state.rollout_control = RolloutControl(
        app.state.engine,
        clock.now,
        app.state.metrics,
        on_change=lambda: getattr(app.state.rollout, "invalidate", lambda: None)(),
    )
    app.state.otp = OtpService(
        app.state.engine, settings, app.state.sms, app.state.email, app.state.metrics
    )
    app.state.staff_auth = StaffAuthService(
        app.state.engine, settings, app.state.email, app.state.metrics
    )
    app.state.staff_accounts = StaffAccountService(app.state.engine, settings, app.state.sms)
    if settings.assistant_mode == "local-scripted" and assistant_model is None:
        # Local only (Settings refuses it elsewhere): a labelled script, no model key.
        from app.local_assistant import LocalKeywordClassifier, LocalScriptedModel

        assistant_model = LocalScriptedModel(app.state.engine, clock)
        assistant_classifier = assistant_classifier or LocalKeywordClassifier()
    elif settings.assistant_mode == "nvidia" and assistant_model is None:
        # Local only too, until NVIDIA's terms are approved. It refuses to start without a key.
        from app import nvidia_assistant

        assistant_model, classifier = nvidia_assistant.build(
            model_api_key("nvidia", "NVIDIA_API_KEY")
        )
        assistant_classifier = assistant_classifier or classifier
    elif settings.assistant_mode == "openrouter" and assistant_model is None:
        # Local only, free models only (Settings checks both). It refuses to start without a key.
        from app import openrouter_assistant

        assistant_model, classifier = openrouter_assistant.build(
            model_api_key("openrouter", "OPENROUTER_API_KEY"), settings.openrouter_model
        )
        assistant_classifier = assistant_classifier or classifier
    elif settings.assistant_mode == "ollama" and assistant_model is None:
        # Local only, models on this computer only (Settings checks both). No key.
        from app import ollama_assistant

        assistant_model, classifier = ollama_assistant.build(settings.ollama_model)
        assistant_classifier = assistant_classifier or classifier
    app.state.assistant_model = assistant_model
    app.state.assistant_classifier = assistant_classifier
    # The pre-screen's breaker, full-card list and outage record, shared by every worker (#118).
    app.state.prescreen_storage = FallbackStorage(
        SharedPrescreenStorage.create(settings, app.state.engine)
    )
    app.state.assistant_sessions = OrderedDict()
    app.state.anonymous_caps = AnonymousCaps(settings, make_prescreen_redis(settings))
    if assistant_model is not None:
        from assistant.rollout import SharedRollout

        from app.assistant_backend import RealBackend

        app.state.rollout = SharedRollout(
            PgRolloutStore(app.state.engine),
            refresh_seconds=settings.rollout_refresh_seconds,
            now=lambda: clock.now().timestamp(),
        )

        app.state.assistant_backend = RealBackend(
            app.state.engine, settings, clock, app.state.sms, app.state.metrics
        )
    app.include_router(health.router)
    app.include_router(catalog.router)
    app.include_router(availability.router)
    app.include_router(auth.router)
    app.include_router(staff_auth.router)
    app.include_router(profiles.router)
    app.include_router(appointments.router)
    app.include_router(bookings.router)
    app.include_router(changes.router)
    app.include_router(waitlist.router)
    app.include_router(staff_accounts.router)
    app.include_router(staff_schedule.router)
    app.include_router(staff_schedule.admin_router)
    app.include_router(privacy.router)
    app.include_router(account_privacy.router)
    app.include_router(handoffs.router)
    app.include_router(handoffs.staff_router)
    app.include_router(admin.router)
    app.include_router(agent_rollout.router)
    app.include_router(assistant.router)
    if dev_routes_enabled(settings, app.state.sms):
        register_dev_routes(app)
    return app


def app_factory() -> FastAPI:
    """Entry point for ``uvicorn app.main:app_factory --factory``."""
    return create_app()
