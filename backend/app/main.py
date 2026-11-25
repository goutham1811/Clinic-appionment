from __future__ import annotations

from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.api import admin, auth, patient, staff
from app.clock import Clock
from app.config import Settings
from app.sms import SmsProvider, build_sms_provider


def create_app(
    settings: Settings | None = None,
    session_factory: sessionmaker[Session] | None = None,
    clock: Clock | None = None,
    sms: SmsProvider | None = None,
) -> FastAPI:
    settings = settings or Settings()
    if session_factory is None:
        engine = create_engine(settings.database_url, pool_pre_ping=True)
        session_factory = sessionmaker(engine, expire_on_commit=False)

    app = FastAPI(title="Clinic backend")
    app.state.settings = settings
    app.state.session_factory = session_factory
    app.state.clock = clock or Clock()
    app.state.sms = sms or build_sms_provider(settings)

    app.include_router(auth.router)
    app.include_router(patient.router)
    app.include_router(staff.router)
    app.include_router(admin.router)

    @app.get("/health", tags=["meta"])
    def health() -> dict:
        return {"status": "ok"}

    return app
