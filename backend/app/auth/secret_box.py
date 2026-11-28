"""Encrypts values the database must not hold in the clear, such as TOTP secrets.

Fernet (AES-128-CBC with an HMAC) from the ``cryptography`` package. The key is derived from
``MFA_ENCRYPTION_KEY`` in the environment, so a database dump alone does not reveal the secrets.
"""

import base64

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


class SecretBox:
    def __init__(self, key_material: str):
        derived = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=None, info=b"clinic-mfa-secret"
        ).derive(key_material.encode())
        self._fernet = Fernet(base64.urlsafe_b64encode(derived))

    def encrypt(self, value: str) -> str:
        return self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, sealed: str) -> str:
        """Raises ``cryptography.fernet.InvalidToken`` for a wrong key or a damaged value."""
        return self._fernet.decrypt(sealed.encode()).decode()
