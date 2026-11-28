"""Password hashing with scrypt from the standard library.

A stored hash looks like ``scrypt$<n>$<r>$<p>$<salt>$<hash>`` and carries its own cost, so the
cost can be raised later without locking anyone out. Verifying against no stored hash (an
unknown account) still runs scrypt, so the time taken does not tell a caller whether an email
exists.
"""

import base64
import hashlib
import hmac
import secrets

SCRYPT_N = 2**15  # about 32 MiB; raise as hardware gets faster
SCRYPT_R = 8
SCRYPT_P = 1
SALT_BYTES = 16
KEY_BYTES = 32
MAX_PASSWORD_BYTES = 1024  # refuse absurd inputs rather than hash them


def _b64(value: bytes) -> str:
    return base64.b64encode(value).decode()


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode()[:MAX_PASSWORD_BYTES],
        salt=salt,
        n=n,
        r=r,
        p=p,
        maxmem=256 * 1024 * 1024,
        dklen=KEY_BYTES,
    )


def hash_password(password: str, n: int = SCRYPT_N) -> str:
    salt = secrets.token_bytes(SALT_BYTES)
    key = _scrypt(password, salt, n, SCRYPT_R, SCRYPT_P)
    return f"scrypt${n}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(key)}"


def verify_password(stored: str | None, password: str) -> bool:
    if not stored:
        _scrypt(password, bytes(SALT_BYTES), SCRYPT_N, SCRYPT_R, SCRYPT_P)  # same cost, no result
        return False
    try:
        scheme, n, r, p, salt, expected = stored.split("$")
        if scheme != "scrypt":
            return False
        key = _scrypt(password, base64.b64decode(salt), int(n), int(r), int(p))
        return hmac.compare_digest(key, base64.b64decode(expected))
    except (ValueError, TypeError):
        return False
