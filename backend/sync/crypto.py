"""End-to-end envelope encryption & X25519 pairing primitives for future Android sync."""

from __future__ import annotations

import base64
import hashlib
import json
import os
from typing import Any

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import x25519
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    HAS_SYNC_CRYPTO = True
except ImportError:
    HAS_SYNC_CRYPTO = False


def generate_device_keypair() -> dict[str, str]:
    """Generate an X25519 keypair and human-readable SHA-256 verification fingerprint."""
    if not HAS_SYNC_CRYPTO:
        raise RuntimeError("Install 'cryptography' for sync pairing crypto.")
    priv = x25519.X25519PrivateKey.generate()
    pub = priv.public_key()
    priv_raw = priv.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_raw = pub.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return {
        "private_key_b64": base64.b64encode(priv_raw).decode("ascii"),
        "public_key_b64": base64.b64encode(pub_raw).decode("ascii"),
        "fingerprint": key_fingerprint(pub_raw),
    }


def key_fingerprint(public_key_raw: bytes) -> str:
    """Short colon-separated SHA-256 fingerprint for side-by-side QR/manual verification."""
    digest = hashlib.sha256(public_key_raw).hexdigest()[:24].upper()
    return ":".join(digest[i : i + 4] for i in range(0, len(digest), 4))


def derive_session_key(local_private_b64: str, peer_public_b64: str, info: bytes = b"clipvault-sync-v1") -> bytes:
    """Perform X25519 ECDH + HKDF-SHA256 to derive a 256-bit symmetric session key."""
    if not HAS_SYNC_CRYPTO:
        raise RuntimeError("Install 'cryptography' for sync session key derivation.")
    priv = x25519.X25519PrivateKey.from_private_bytes(base64.b64decode(local_private_b64))
    peer_pub = x25519.X25519PublicKey.from_public_bytes(base64.b64decode(peer_public_b64))
    shared = priv.exchange(peer_pub)
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(shared)


def seal_envelope(session_key: bytes, payload: dict[str, Any], aad: bytes = b"clipvault-v2") -> dict[str, str]:
    """Encrypt a sync payload JSON object into an authenticated AES-256-GCM envelope."""
    if not HAS_SYNC_CRYPTO:
        raise RuntimeError("Install 'cryptography' for envelope encryption.")
    nonce = os.urandom(12)
    plaintext = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ct = AESGCM(session_key).encrypt(nonce, plaintext, aad)
    return {
        "alg": "AES-256-GCM",
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "ciphertext": base64.b64encode(ct).decode("ascii"),
    }


def open_envelope(session_key: bytes, envelope: dict[str, str], aad: bytes = b"clipvault-v2") -> dict[str, Any]:
    """Verify and decrypt a sync payload envelope."""
    if not HAS_SYNC_CRYPTO:
        raise RuntimeError("Install 'cryptography' for envelope decryption.")
    nonce = base64.b64decode(envelope["nonce"])
    ct = base64.b64decode(envelope["ciphertext"])
    pt = AESGCM(session_key).decrypt(nonce, ct, aad)
    return json.loads(pt.decode("utf-8"))
