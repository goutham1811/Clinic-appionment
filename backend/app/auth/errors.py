from __future__ import annotations


class RateLimited(Exception):
    def __init__(self, retry_after: int):
        super().__init__("rate limited")
        self.retry_after = max(1, retry_after)


class InvalidCode(Exception):
    """Wrong, expired, used or exhausted OTP. Deliberately not more specific."""


class InvalidCredentials(Exception):
    """Wrong email, password or code, locked account, or MFA not enrolled. Deliberately generic."""
