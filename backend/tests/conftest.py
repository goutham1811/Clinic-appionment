from __future__ import annotations

import datetime as dt
import re

import pyotp
import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import security
from app.api.deps import client_ip
from app.config import Settings
from app.main import create_app
from app.models import Base
from app.seed import seed_database

# Cheap hashing so tests stay fast. Production uses the argon2 defaults.
security._hasher = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
security._DUMMY_HASH = security._hasher.hash("dummy")


class FakeClock:
    def __init__(self) -> None:
        self.current = dt.datetime(2026, 3, 2, 10, 0, tzinfo=dt.timezone.utc)

    def now(self) -> dt.datetime:
        return self.current

    def advance(self, **kwargs: int) -> None:
        self.current += dt.timedelta(**kwargs)


class CapturingSms:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def send(self, to: str, message: str) -> None:
        self.messages.append((to, message))

    def last_code(self) -> str:
        return re.search(r"\b(\d{6})\b", self.messages[-1][1]).group(1)


class FakeIp:
    value = "203.0.113.10"


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def sms() -> CapturingSms:
    return CapturingSms()


@pytest.fixture
def ip() -> FakeIp:
    return FakeIp()


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(environment="test", database_url=f"sqlite:///{tmp_path / 'test.db'}")


@pytest.fixture
def session_factory(settings):
    engine = create_engine(settings.database_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def db(session_factory):
    with session_factory() as session:
        yield session


@pytest.fixture
def app(settings, session_factory, clock, sms, ip):
    application = create_app(settings=settings, session_factory=session_factory, clock=clock, sms=sms)
    application.dependency_overrides[client_ip] = lambda: ip.value
    return application


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app)


@pytest.fixture
def creds(db):
    """Seeded demo data and the generated staff, admin and privacy officer logins."""
    return seed_database(db)


# ---- helpers -------------------------------------------------------------------------------

def login_patient(client: TestClient, sms: CapturingSms, phone: str) -> str:
    assert client.post("/auth/otp/request", json={"phone": phone}).status_code == 202
    r = client.post("/auth/otp/verify", json={"phone": phone, "code": sms.last_code()})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def staff_login(client: TestClient, clock: FakeClock, c, *, password=None, code=None):
    code = code if code is not None else pyotp.TOTP(c.totp_secret).at(clock.now())
    return client.post(
        "/auth/staff/login",
        json={"email": c.email, "password": password or c.password, "totp_code": code},
    )


def staff_token(client: TestClient, clock: FakeClock, c) -> str:
    r = staff_login(client, clock, c)
    assert r.status_code == 200, r.text
    return r.json()["token"]


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}
