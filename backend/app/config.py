"""Settings come from environment variables (see ``.env.example``). No secrets in the repo."""

import os
import re
from ipaddress import ip_network
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

HOSTED_ENVIRONMENTS = {"staging", "production"}
VERIFIED_SSL_MODES = {"verify-full", "verify-ca"}
# Local and test runs only. Hosted environments must supply their own (see ``.env.example``).
DEV_SLOT_TOKEN_SECRET = "local-development-slot-token-secret"
MIN_SECRET_LENGTH = 32
DEV_AUTH_SECRET = "dev-only-secret-not-for-hosted-use"
DEV_MFA_ENCRYPTION_KEY = "dev-only-mfa-key-not-for-hosted-use"


def model_api_key(mode: str, name: str) -> str:
    """A model key, from the environment of the person who runs the server, only.

    It is not a setting: a setting could also be read from ``.env`` and shown with the others.
    """
    from assistant.nvidia import MAX_KEY_LENGTH

    key = os.environ.get(name, "").strip()
    if not key:
        raise ValueError(
            f"assistant_mode {mode} needs {name}: set it in the shell that starts the server "
            "(not in .env), then start again"
        )
    if (
        len(key) > MAX_KEY_LENGTH
        or any(ch.isspace() for ch in key)
        or not key.isascii()
        or not key.isprintable()
    ):
        raise ValueError(f"{name} does not look like a single API key: set only the key itself")
    return key


class Settings(BaseSettings):
    # hide_input_in_errors: a startup error names the setting and never prints the values, which
    # could be a key or another secret from .env.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    environment: str = "local"  # local | test | staging | production
    database_url: str = "postgresql+psycopg://clinic:clinic@localhost:5432/clinic"
    # TLS to PostgreSQL. Hosted environments must verify the server certificate.
    database_sslmode: str | None = None
    database_sslrootcert: str | None = None
    redis_url: str = "redis://localhost:6379/0"
    sms_provider: str = "fake"
    # "local-scripted": a fixed script stands in for the model so the chat answers without a key.
    # Local only: Settings refuses it anywhere else (app/local_assistant.py).
    # "nvidia": the real model (app/nvidia_assistant.py). Also local only, until NVIDIA's terms are
    # approved (plan D55, D56); lifting that needs the owner's approval. The server needs
    # NVIDIA_API_KEY in its shell (create_app checks it); the worker and the scripts do not.
    # "openrouter": a free model for testing the chat (app/openrouter_assistant.py). Local only. The
    # server needs OPENROUTER_API_KEY in its shell, in the same way.
    # "ollama": a model running in Ollama on this computer (app/ollama_assistant.py). Local only,
    # no key.
    assistant_mode: Literal["", "local-scripted", "nvidia", "openrouter", "ollama"] = ""
    # The model of the "openrouter" mode. Its page lists it as free, with tool calling (2026-12-24).
    openrouter_model: str = "nvidia/nemotron-3.5-lightning:free"
    # The model of the "ollama" mode. It must support tool calling; pull it first.
    ollama_model: str = "qwen3.5:4b"
    # MSG91 (sms_provider="msg91"). All three come from the environment, never the repo. The auth
    # key is a secret. Template ids are the DLT-approved ids, keyed by catalog key
    # (app/notifications/templates.py), e.g. MSG91_TEMPLATE_IDS='{"login_otp": "..."}'.
    msg91_auth_key: SecretStr | None = None
    msg91_sender_id: str | None = None
    msg91_template_ids: dict[str, str] = {}
    # Signs slot tokens (plan section 7). A secret: set it in the environment, never in the repo.
    slot_token_secret: str = DEV_SLOT_TOKEN_SECRET
    email_provider: str = "fake"
    # How long an API worker may keep its copy of the shared agent rollout state before it reads
    # PostgreSQL again. A disable or rollback is in effect on every worker within this many
    # seconds (issue #113, docs/runbook.md). Lower is faster and costs one small query per worker.
    rollout_refresh_seconds: float = Field(5, gt=0, le=300)

    # Keys the HMAC that hides phones, IPs and OTP codes in the database. Set it in hosted
    # environments (see .env.example); the default only exists so local runs work.
    auth_secret: str = DEV_AUTH_SECRET
    # Encrypts staff TOTP secrets before they are stored (plan section 12). Hosted environments
    # must set it; losing it means every staff member must enrol their authenticator again.
    mfa_encryption_key: str = DEV_MFA_ENCRYPTION_KEY

    # OTP (plan section 8.5 gate 12, D13, D40, D48). Limits count OTPs actually sent, per hour.
    # Each must be a whole number from 1 up to its ceiling: startup fails on zero, a negative,
    # a non-number or a value above the ceiling, never a request. The ceilings keep an expiry
    # that cannot overflow and stop a typo from switching brute-force protection off.
    otp_ttl_minutes: int = Field(5, gt=0, le=1440)  # at most one day
    otp_max_attempts: int = Field(5, gt=0, le=20)  # wrong guesses allowed per code
    otp_per_phone_per_hour: int = Field(3, gt=0, le=20)
    otp_per_ip_per_hour: int = Field(10, gt=0, le=100)
    otp_per_allowlisted_ip_per_hour: int = Field(50, gt=0, le=1000)  # branch allow-list (D48)
    # Anonymous chat caps (plan D41, D49). Counted apart from the OTP limits above.
    anonymous_messages_per_session: int = Field(20, gt=0, le=1000)
    anonymous_messages_per_ip_per_hour: int = Field(100, gt=0, le=100000)
    anonymous_daily_message_budget: int = Field(1000, gt=0, le=10000000)  # placeholder (D49)
    otp_branch_ip_allowlist: list[str] = []  # IP addresses or networks, e.g. "198.51.100.0/24"
    # Proxies in front of the app that we trust. 0: read the socket address and ignore
    # X-Forwarded-For. N: the client is the Nth entry from the right of X-Forwarded-For, i.e.
    # the address the nearest trusted proxy saw (D48). 0 to 10; no real chain is longer.
    trusted_proxy_hops: int = Field(0, ge=0, le=10)

    # Handoff (plan section 8.6, D4, D32). Unanswered tickets show the branch phone after this
    # many minutes in staffed hours; silent tickets auto-close after this many hours.
    handoff_fallback_minutes: int = 15
    handoff_auto_close_hours: int = 24
    # Where the content-free SMS nudge sends the patient: the chat, which starts a fresh OTP login.
    chat_url: str = "http://localhost:5173/"

    @field_validator("otp_branch_ip_allowlist")
    @classmethod
    def allowlist_entries_are_addresses_or_networks(cls, value: list[str]) -> list[str]:
        for entry in value:
            ip_network(entry, strict=False)  # raises ValueError on anything else
        return value

    @model_validator(mode="after")
    def assistant_modes_are_local_only(self) -> "Settings":
        if self.assistant_mode and self.environment != "local":
            raise ValueError(f"assistant_mode {self.assistant_mode} is for ENVIRONMENT=local only")
        return self

    @model_validator(mode="after")
    def openrouter_uses_free_models_only(self) -> "Settings":
        # One model id with one variant, ":free": "x:online:free" or a preset could add paid extras.
        if self.assistant_mode == "openrouter" and not re.fullmatch(
            r"[^\s:@,]+:free", self.openrouter_model
        ):
            raise ValueError(
                "OPENROUTER_MODEL must be one model id that ends in ':free': "
                "this mode uses free models only"
            )
        return self

    @model_validator(mode="after")
    def ollama_uses_local_models_only(self) -> "Settings":
        # Ollama runs a tag ending in "cloud" (":cloud", ":120b-cloud") on its own servers.
        if self.assistant_mode == "ollama" and not re.fullmatch(
            r"(?!.*cloud$)\S+", self.ollama_model, re.IGNORECASE
        ):
            raise ValueError(
                "OLLAMA_MODEL must name one model that runs on this computer, "
                "not an Ollama cloud model"
            )
        return self

    @model_validator(mode="after")
    def msg91_is_fully_configured(self) -> "Settings":
        if self.sms_provider != "msg91":
            return self
        from app.notifications.templates import CATALOG

        if self.msg91_auth_key is None or not self.msg91_auth_key.get_secret_value():
            raise ValueError("msg91_auth_key is required when sms_provider is msg91")
        if not self.msg91_sender_id:
            raise ValueError("msg91_sender_id is required when sms_provider is msg91")
        missing = sorted(set(CATALOG) - {k for k, v in self.msg91_template_ids.items() if v})
        if missing:
            raise ValueError(f"msg91_template_ids has no id for: {', '.join(missing)}")
        return self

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
            if self.auth_secret == DEV_AUTH_SECRET:
                raise ValueError(f"auth_secret must be set in {self.environment}")
            if (
                self.mfa_encryption_key == DEV_MFA_ENCRYPTION_KEY
                or len(self.mfa_encryption_key) < MIN_SECRET_LENGTH
            ):
                raise ValueError(
                    f"mfa_encryption_key must be set to a secret of at least {MIN_SECRET_LENGTH} "
                    f"characters in {self.environment}"
                )
        return self
