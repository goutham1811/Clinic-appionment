"""Settings come from environment variables (see ``.env.example``). No secrets in the repo."""

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

HOSTED_ENVIRONMENTS = {"staging", "production"}
VERIFIED_SSL_MODES = {"verify-full", "verify-ca"}
# Local and test runs only. Hosted environments must supply their own (see ``.env.example``).
DEV_SLOT_TOKEN_SECRET = "local-development-slot-token-secret"
MIN_SECRET_LENGTH = 32


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "local"  # local | test | staging | production
    database_url: str = "postgresql+psycopg://clinic:clinic@localhost:5432/clinic"
    # TLS to PostgreSQL. Hosted environments must verify the server certificate.
    database_sslmode: str | None = None
    database_sslrootcert: str | None = None
    redis_url: str = "redis://localhost:6379/0"
    sms_provider: str = "fake"
    # Signs slot tokens (plan section 7). A secret: set it in the environment, never in the repo.
    slot_token_secret: str = DEV_SLOT_TOKEN_SECRET

    @model_validator(mode="after")
    def hosted_environments_are_secured(self) -> "Settings":
        if self.environment in HOSTED_ENVIRONMENTS:
            if self.database_sslmode not in VERIFIED_SSL_MODES:
                raise ValueError(
                    "database_sslmode must be 'verify-full' or 'verify-ca' in "
                    f"{self.environment}: PostgreSQL traffic must be encrypted and verified"
                )
            if not self.redis_url.startswith("rediss://"):
                raise ValueError(f"redis_url must use rediss:// (TLS) in {self.environment}")
            if (
                self.slot_token_secret == DEV_SLOT_TOKEN_SECRET
                or len(self.slot_token_secret) < MIN_SECRET_LENGTH
            ):
                raise ValueError(
                    f"slot_token_secret must be set to a secret of at least {MIN_SECRET_LENGTH} "
                    f"characters in {self.environment}"
                )
        return self
