import pytest
from pydantic import ValidationError

from app.config import Settings
from app.db import connect_args

PG = "postgresql+psycopg://clinic:clinic@db.example.invalid:5432/clinic"
SECURE_REDIS = "rediss://cache.example.invalid:6380/0"
SECRET = "a-long-random-secret-for-tests-only-0123456789"


def test_local_and_test_environments_allow_plaintext_connections():
    for env in ("local", "test"):
        Settings(environment=env, database_url=PG, redis_url="redis://localhost:6379/0")


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_hosted_environments_require_verified_tls_to_postgres(environment):
    with pytest.raises(ValidationError, match="database_sslmode"):
        Settings(environment=environment, database_url=PG, redis_url=SECURE_REDIS)
    with pytest.raises(ValidationError, match="database_sslmode"):
        Settings(
            environment=environment,
            database_url=PG,
            redis_url=SECURE_REDIS,
            database_sslmode="require",  # encrypts but does not verify the server
        )
    Settings(
        environment=environment,
        database_url=PG,
        redis_url=SECURE_REDIS,
        database_sslmode="verify-full",
        database_sslrootcert="/etc/ssl/certs/provider-ca.pem",
        slot_token_secret=SECRET,
        auth_secret="x" * 32,
        mfa_encryption_key="m" * 32,
    )


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_hosted_environments_require_a_real_slot_token_secret(environment):
    hosted = dict(
        environment=environment,
        database_url=PG,
        redis_url=SECURE_REDIS,
        database_sslmode="verify-full",
        auth_secret="x" * 32,
        mfa_encryption_key="m" * 32,
    )
    with pytest.raises(ValidationError, match="slot_token_secret"):
        Settings(**hosted)  # the development default is refused
    with pytest.raises(ValidationError, match="slot_token_secret"):
        Settings(**hosted, slot_token_secret="too-short")
    Settings(**hosted, slot_token_secret=SECRET)


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_hosted_environments_require_tls_to_redis(environment):
    with pytest.raises(ValidationError, match="redis_url"):
        Settings(
            environment=environment,
            database_url=PG,
            redis_url="redis://cache.example.invalid:6379/0",
            database_sslmode="verify-full",
        )


def test_engine_passes_tls_settings_and_pins_the_session_to_utc():
    settings = Settings(
        environment="production",
        database_url=PG,
        redis_url=SECURE_REDIS,
        database_sslmode="verify-full",
        database_sslrootcert="/etc/ssl/certs/provider-ca.pem",
        slot_token_secret=SECRET,
        auth_secret="x" * 32,
        mfa_encryption_key="m" * 32,
    )
    kwargs = connect_args(settings)
    assert kwargs["sslmode"] == "verify-full"
    assert kwargs["sslrootcert"] == "/etc/ssl/certs/provider-ca.pem"
    assert "timezone=UTC" in kwargs["options"]


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_hosted_environments_refuse_the_default_auth_secret(environment):
    hosted = {
        "environment": environment,
        "database_url": PG,
        "redis_url": SECURE_REDIS,
        "database_sslmode": "verify-full",
        "slot_token_secret": SECRET,
        "mfa_encryption_key": "m" * 32,
    }
    with pytest.raises(ValidationError, match="auth_secret"):
        Settings(**hosted)
    Settings(**hosted, auth_secret="x" * 32)


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_hosted_environments_require_a_real_mfa_encryption_key(environment):
    hosted = {
        "environment": environment,
        "database_url": PG,
        "redis_url": SECURE_REDIS,
        "database_sslmode": "verify-full",
        "slot_token_secret": SECRET,
        "auth_secret": "x" * 32,
    }
    with pytest.raises(ValidationError, match="mfa_encryption_key"):
        Settings(**hosted)  # the development default is refused
    with pytest.raises(ValidationError, match="mfa_encryption_key"):
        Settings(**hosted, mfa_encryption_key="too-short")
    Settings(**hosted, mfa_encryption_key="m" * 32)


def test_the_branch_allow_list_must_hold_ip_addresses_or_networks():
    Settings(environment="test", otp_branch_ip_allowlist=["198.51.100.20", "203.0.113.0/24"])
    with pytest.raises(ValidationError):
        Settings(environment="test", otp_branch_ip_allowlist=["not-an-ip"])


OTP_NUMBER_SETTINGS = [
    "otp_ttl_minutes",
    "otp_max_attempts",
    "otp_per_phone_per_hour",
    "otp_per_ip_per_hour",
    "otp_per_allowlisted_ip_per_hour",
]


@pytest.mark.parametrize("name", OTP_NUMBER_SETTINGS)
@pytest.mark.parametrize("value", [0, -1])
def test_a_zero_or_negative_otp_setting_stops_startup_and_names_the_setting(name, value):
    with pytest.raises(ValidationError, match=name):
        Settings(environment="test", **{name: value})


@pytest.mark.parametrize("name", OTP_NUMBER_SETTINGS)
def test_the_smallest_valid_otp_setting_still_starts(name):
    assert getattr(Settings(environment="test", **{name: 1}), name) == 1
