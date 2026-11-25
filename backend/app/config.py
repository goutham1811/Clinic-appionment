from __future__ import annotations

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEV_SECRET = "dev-insecure-secret-change-me"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CLINIC_", env_file=".env", extra="ignore")

    environment: str = "dev"  # dev, test or production
    database_url: str = "sqlite:///./clinic-dev.db"
    secret_key: str = DEV_SECRET
    sms_provider: str = "console"  # console is dev only; a real provider needs DLT approval (#15)

    # Patient OTP
    otp_ttl_seconds: int = 300
    otp_max_attempts: int = 5
    otp_max_per_phone_per_hour: int = 3
    otp_max_per_ip_per_hour: int = 10

    # Sessions: 30 minutes idle, 12 hours hard cap, no remembered devices
    patient_idle_seconds: int = 30 * 60
    patient_max_seconds: int = 12 * 60 * 60
    staff_idle_seconds: int = 30 * 60
    staff_max_seconds: int = 12 * 60 * 60

    # Staff and admin lockout
    max_failed_logins: int = 5
    lockout_seconds: int = 15 * 60

    @model_validator(mode="after")
    def _no_dev_secret_in_production(self) -> "Settings":
        if self.environment == "production" and self.secret_key == DEV_SECRET:
            raise ValueError("CLINIC_SECRET_KEY must be set in production")
        return self

    def session_limits(self, kind: str) -> tuple[int, int]:
        """(idle seconds, hard cap seconds) for a session kind."""
        if kind == "patient":
            return self.patient_idle_seconds, self.patient_max_seconds
        return self.staff_idle_seconds, self.staff_max_seconds
