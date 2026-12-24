"""Optional passphrase-based AES-256-GCM encryption for ClipVault local storage.

Security design:
- Strictly opt-in; never enabled silently and never uses a hardcoded key.
- Derives a 256-bit key using PBKDF2-HMAC-SHA256 (200,000 iterations) + random 16-byte salt.
- Holds the derived key ONLY in RAM while unlocked; locking immediately clears it.
- Encrypts sensitive text fields (content, html_content, note, ocr_text) with random
  12-byte nonces per field using AES-256-GCM (authenticated encryption).
- Uses an explicit 'cv2e:' prefix so legacy plaintext rows migrate safely and remain readable.
"""

from __future__ import annotations

import base64
import json
import os
import threading
from typing import Optional

ENCRYPTED_PREFIX = "cv2e:"
VERIFIER_PLAINTEXT = b"ClipVault-v2-Key-Verifier"
PBKDF2_ITERATIONS = 200_000

try:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    HAS_CRYPTO = True
except ImportError:
    InvalidTag = Exception  # type: ignore[assignment,misc]
    AESGCM = None  # type: ignore[assignment]
    PBKDF2HMAC = None  # type: ignore[assignment]
    hashes = None  # type: ignore[assignment]
    HAS_CRYPTO = False


def derive_key(passphrase: str, salt: bytes, iterations: int = PBKDF2_ITERATIONS) -> bytes:
    if not HAS_CRYPTO:
        raise RuntimeError("The 'cryptography' package is required for vault encryption.")
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def encrypt_value(key: bytes, plaintext: str) -> str:
    if not plaintext:
        return plaintext
    if plaintext.startswith(ENCRYPTED_PREFIX):
        return plaintext
    aes = AESGCM(key)
    nonce = os.urandom(12)
    ct = aes.encrypt(nonce, plaintext.encode("utf-8", errors="replace"), None)
    blob = base64.b64encode(nonce + ct).decode("ascii")
    return f"{ENCRYPTED_PREFIX}{blob}"


def decrypt_value(key: Optional[bytes], value: str) -> str:
    if not value or not value.startswith(ENCRYPTED_PREFIX):
        return value
    if key is None:
        return "[Encrypted — unlock vault to view]"
    try:
        raw = base64.b64decode(value[len(ENCRYPTED_PREFIX) :])
        if len(raw) < 13:
            return "[Encrypted — corrupted payload]"
        nonce, ct = raw[:12], raw[12:]
        pt = AESGCM(key).decrypt(nonce, ct, None)
        return pt.decode("utf-8", errors="replace")
    except InvalidTag:
        return "[Encrypted — invalid key]"
    except Exception:
        return "[Encrypted — unable to decrypt]"


def is_encrypted_value(value: Optional[str]) -> bool:
    return bool(value and value.startswith(ENCRYPTED_PREFIX))


class VaultCrypto:
    """Thread-safe in-memory key holder for optional vault encryption."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._enabled: bool = False
        self._salt: Optional[bytes] = None
        self._verifier: Optional[str] = None
        self._iterations: int = PBKDF2_ITERATIONS
        self._key: Optional[bytes] = None

    @property
    def available(self) -> bool:
        return HAS_CRYPTO

    def load_config(self, config_json: Optional[str]) -> None:
        """Load public encryption metadata (salt + encrypted verifier, NEVER the key)."""
        with self._lock:
            if not config_json:
                self._enabled = False
                self._salt = None
                self._verifier = None
                self._iterations = PBKDF2_ITERATIONS
                return
            try:
                cfg = json.loads(config_json)
            except ValueError:
                return
            self._enabled = bool(cfg.get("enabled", False))
            salt_b64 = cfg.get("salt")
            self._salt = base64.b64decode(salt_b64) if salt_b64 else None
            self._verifier = cfg.get("verifier")
            self._iterations = int(cfg.get("iterations", PBKDF2_ITERATIONS))

    def dump_config(self) -> str:
        with self._lock:
            return json.dumps(
                {
                    "enabled": self._enabled,
                    "salt": base64.b64encode(self._salt).decode("ascii") if self._salt else None,
                    "verifier": self._verifier,
                    "iterations": self._iterations,
                    "algorithm": "AES-256-GCM",
                    "kdf": "PBKDF2-HMAC-SHA256",
                }
            )

    @property
    def is_enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def is_unlocked(self) -> bool:
        with self._lock:
            if not self._enabled:
                return True
            return self._key is not None

    def status(self) -> dict[str, object]:
        with self._lock:
            return {
                "available": HAS_CRYPTO,
                "enabled": self._enabled,
                "unlocked": (not self._enabled) or (self._key is not None),
                "algorithm": "AES-256-GCM" if self._enabled else None,
            }

    def enable(self, passphrase: str) -> tuple[bytes, str]:
        if not HAS_CRYPTO:
            raise RuntimeError("Install 'cryptography' to enable local vault encryption.")
        if len(passphrase) < 6:
            raise ValueError("Passphrase must be at least 6 characters long.")
        salt = os.urandom(16)
        key = derive_key(passphrase, salt, PBKDF2_ITERATIONS)
        aes = AESGCM(key)
        nonce = os.urandom(12)
        verifier_ct = aes.encrypt(nonce, VERIFIER_PLAINTEXT, None)
        verifier = base64.b64encode(nonce + verifier_ct).decode("ascii")
        with self._lock:
            self._enabled = True
            self._salt = salt
            self._verifier = verifier
            self._iterations = PBKDF2_ITERATIONS
            self._key = key
            return key, self.dump_config()

    def disable(self) -> str:
        with self._lock:
            self._enabled = False
            self._salt = None
            self._verifier = None
            self._key = None
            return self.dump_config()

    def unlock(self, passphrase: str) -> bool:
        if not HAS_CRYPTO:
            raise RuntimeError("Install 'cryptography' to unlock encrypted vault.")
        with self._lock:
            if not self._enabled or not self._salt or not self._verifier:
                return True
            candidate = derive_key(passphrase, self._salt, self._iterations)
            try:
                raw = base64.b64decode(self._verifier)
                nonce, ct = raw[:12], raw[12:]
                pt = AESGCM(candidate).decrypt(nonce, ct, None)
                if pt == VERIFIER_PLAINTEXT:
                    self._key = candidate
                    return True
            except Exception:
                return False
            return False

    def lock(self) -> None:
        with self._lock:
            self._key = None

    def get_key(self) -> Optional[bytes]:
        with self._lock:
            return self._key

    def encrypt_if_enabled(self, text: Optional[str]) -> tuple[Optional[str], bool]:
        if text is None or text == "":
            return text, False
        with self._lock:
            if not self._enabled:
                return text, False
            if self._key is None:
                raise RuntimeError("Vault is locked. Unlock before modifying encrypted records.")
            return encrypt_value(self._key, text), True

    def decrypt_if_needed(self, text: Optional[str]) -> Optional[str]:
        if text is None or not text.startswith(ENCRYPTED_PREFIX):
            return text
        with self._lock:
            return decrypt_value(self._key, text)
