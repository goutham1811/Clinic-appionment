from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import availability, catalog, health
from app.cache import make_redis
from app.clock import Clock, SystemClock
from app.config import Settings
from app.db import make_engine
from app.notifications.sms import SmsProvider, get_sms_provider


def create_app(
    settings: Settings | None = None,
    clock: Clock | None = None,
    sms: SmsProvider | None = None,
) -> FastAPI:
    """Build the app. Tests pass a fake clock and the fake SMS provider."""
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
    app.include_router(health.router)
    app.include_router(catalog.router)
    app.include_router(availability.router)
    return app


def app_factory() -> FastAPI:
    """Entry point for ``uvicorn app.main:app_factory --factory``."""
    return create_app()
