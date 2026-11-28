"""Unit tests for the pieces under staff login: TOTP (RFC 6238), passwords, the secret box."""

from datetime import UTC, datetime

import pytest
from cryptography.fernet import InvalidToken

from app.auth.passwords import hash_password, verify_password
from app.auth.secret_box import SecretBox
from app.auth.totp import code_at, new_secret, provisioning_uri, verify_code

# RFC 6238 appendix B: the SHA-1 secret "12345678901234567890", shown here in base32.
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"


@pytest.mark.parametrize(
    ("unix_time", "expected"),
    [(59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (2000000000, "279037")],
)
def test_totp_matches_the_rfc_6238_vectors(unix_time, expected):
    assert code_at(RFC_SECRET, datetime.fromtimestamp(unix_time, UTC)) == expected


def test_a_code_is_accepted_one_step_either_side_but_not_two():
    at = datetime(2026, 3, 2, 3, 30, tzinfo=UTC)
    secret = new_secret()
    code = code_at(secret, at)
    step = int(at.timestamp()) // 30
    assert verify_code(secret, code, at, last_step=None) == step
    assert verify_code(secret, code, datetime.fromtimestamp(at.timestamp() + 30, UTC), None) == step
    assert verify_code(secret, code, datetime.fromtimestamp(at.timestamp() + 90, UTC), None) is None


def test_a_code_cannot_be_used_twice():
    at = datetime(2026, 3, 2, 3, 30, tzinfo=UTC)
    secret = new_secret()
    code = code_at(secret, at)
    step = verify_code(secret, code, at, last_step=None)
    assert verify_code(secret, code, at, last_step=step) is None


@pytest.mark.parametrize("candidate", ["", "12345", "1234567", "abcdef", "12 456"])
def test_malformed_codes_are_rejected(candidate):
    at = datetime(2026, 3, 2, 3, 30, tzinfo=UTC)
    assert verify_code(new_secret(), candidate, at, last_step=None) is None


def test_the_provisioning_uri_carries_the_secret_and_issuer():
    uri = provisioning_uri("ABCDEFGH", "front.desk@example.invalid")
    assert uri.startswith("otpauth://totp/")
    assert "secret=ABCDEFGH" in uri and "issuer=" in uri


def test_a_password_hash_verifies_only_the_right_password():
    stored = hash_password("a long enough passphrase", n=2**4)
    assert "a long enough passphrase" not in stored
    assert verify_password(stored, "a long enough passphrase")
    assert not verify_password(stored, "a different passphrase")
    assert hash_password("a long enough passphrase", n=2**4) != stored  # salted


def test_a_missing_or_garbled_hash_never_verifies():
    assert not verify_password(None, "anything at all")
    assert not verify_password("not-a-hash", "anything at all")


def test_the_secret_box_round_trips_and_hides_the_value():
    box = SecretBox("a-test-only-key-with-enough-length-0123456789")
    sealed = box.encrypt("JBSWY3DPEHPK3PXP")
    assert "JBSWY3DPEHPK3PXP" not in sealed
    assert box.decrypt(sealed) == "JBSWY3DPEHPK3PXP"
    with pytest.raises(InvalidToken):
        SecretBox("another-test-only-key-with-enough-length-01").decrypt(sealed)
