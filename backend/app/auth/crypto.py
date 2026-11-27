"""Keyed hashes so phones, IPs and OTP codes are never stored in the clear."""

import hashlib
import hmac
import secrets


def keyed_hash(secret: str, purpose: str, value: str) -> str:
    """HMAC-SHA256 of ``value``; ``purpose`` keeps hashes of different kinds apart."""
    return hmac.new(secret.encode(), f"{purpose}:{value}".encode(), hashlib.sha256).hexdigest()


def new_otp_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Session tokens carry 256 bits of entropy, so a plain hash is enough to store them."""
    return hashlib.sha256(token.encode()).hexdigest()


def codes_match(expected_hash: str, candidate_hash: str) -> bool:
    return hmac.compare_digest(expected_hash, candidate_hash)
