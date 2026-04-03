"""Fernet + PBKDF2 encrypted credential vault.

Encrypts service account credentials at rest using a master password
provided by the owner at startup. The master password is never persisted.
"""

import base64
import json
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC


_PBKDF2_ITERATIONS = 600_000


def _derive_key(master_password: str, salt: bytes) -> bytes:
    """Derive a Fernet-compatible key from master password + salt."""
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=_PBKDF2_ITERATIONS,
    )
    return base64.urlsafe_b64encode(kdf.derive(master_password.encode()))


class Vault:
    """Encrypted credential vault backed by Fernet symmetric encryption."""

    def __init__(self, master_password: str) -> None:
        self._master_password = master_password

    def encrypt(self, credentials: dict) -> tuple[bytes, bytes]:
        """Encrypt credentials dict. Returns (encrypted_data, salt)."""
        salt = os.urandom(16)
        key = _derive_key(self._master_password, salt)
        f = Fernet(key)
        plaintext = json.dumps(credentials).encode()
        encrypted = f.encrypt(plaintext)
        return encrypted, salt

    def decrypt(self, encrypted_data: bytes, salt: bytes) -> dict:
        """Decrypt credentials. Raises InvalidToken if master password is wrong."""
        key = _derive_key(self._master_password, salt)
        f = Fernet(key)
        plaintext = f.decrypt(encrypted_data)
        return json.loads(plaintext.decode())

    def verify_password(self, salt_path: Path) -> bool:
        """Verify master password against stored salt (if exists).

        On first run, creates a verification token.
        On subsequent runs, verifies the password matches.
        """
        verify_path = salt_path.parent / "vault_verify.bin"
        verify_salt_path = salt_path

        if verify_path.exists() and verify_salt_path.exists():
            try:
                salt = verify_salt_path.read_bytes()
                encrypted = verify_path.read_bytes()
                data = self.decrypt(encrypted, salt)
                return data.get("verify") == "todero"
            except (InvalidToken, Exception):
                return False
        else:
            salt_path.parent.mkdir(parents=True, exist_ok=True)
            encrypted, salt = self.encrypt({"verify": "todero"})
            verify_salt_path.write_bytes(salt)
            verify_path.write_bytes(encrypted)
            return True
