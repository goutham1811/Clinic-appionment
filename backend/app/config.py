"""Settings come from environment variables (see ``.env.example``). No secrets in the repo."""

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

HOSTED_ENVIRONMENTS = {"staging", "production"}
VERIFIED_SSL_MODES = {"verify-full", "verify-ca"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "local"  # local | test | staging | production
    database_url: str = "postgresql+psycopg://clinic:clinic@localhost:5432/clinic"
    # TLS to PostgreSQL. Hosted environments must verify the server certificate.
    database_sslmode: str | None = None
    database_sslrootcert: str | None = None
    redis_url: str = "redis://localhost:6379/0"
    sms_provider: str = "fake"

    @model_validator(mode="after")
    def hosted_environments_encrypt_in_transit(self) -> "Settings":
        if self.environment in HOSTED_ENVIRONMENTS:
            if self.database_sslmode not in VERIFIED_SSL_MODES:
                raise ValueError(
                    "database_sslmode must be 'verify-full' or 'verify-ca' in "
                    f"{self.environment}: PostgreSQL traffic must be encrypted and verified"
                )
            if not self.redis_url.startswith("rediss://"):
                raise ValueError(f"redis_url must use rediss:// (TLS) in {self.environment}")
        return self
