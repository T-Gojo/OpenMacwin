"""Authenticated encryption for the wire protocol.

Every frame is AES-256-GCM sealed under a key derived from the shared pairing
secret, so a peer that does not hold the secret cannot read traffic, inject a
clipboard payload, or even complete a handshake.
"""

from __future__ import annotations

import hashlib
import hmac
import os

SALT = b"macwinshare/v1/salt"
INFO_AEAD = b"macwinshare/v1/aead-key"
INFO_FINGERPRINT = b"macwinshare/v1/fingerprint"

NONCE_LEN = 12
TAG_LEN = 16


class CryptoUnavailable(RuntimeError):
    """The `cryptography` package is not installed."""


class DecryptError(ValueError):
    """Frame failed authentication - wrong secret, or tampered/corrupt data."""


def _hkdf(secret: bytes, info: bytes, length: int = 32) -> bytes:
    """HKDF-SHA256. Uses only hashlib so key handling needs no third-party code."""
    prk = hmac.new(SALT, secret, hashlib.sha256).digest()
    out, block, counter = b"", b"", 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        out += block
        counter += 1
    return out[:length]


def derive_key(secret: str) -> bytes:
    return _hkdf(secret.strip().encode("utf-8"), INFO_AEAD, 32)


def fingerprint(secret: str) -> str:
    """Short, non-reversible tag for a secret, so two devices can be compared
    without either printing the secret itself."""
    digest = _hkdf(secret.strip().encode("utf-8"), INFO_FINGERPRINT, 8)
    hexed = digest.hex().upper()
    return "-".join(hexed[i : i + 4] for i in range(0, 16, 4))


def _aesgcm(key: bytes):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:  # pragma: no cover - environment dependent
        raise CryptoUnavailable(
            "The 'cryptography' package is required.\n"
            "Install it with:  python -m pip install cryptography"
        ) from exc
    return AESGCM(key)


def crypto_available() -> bool:
    try:
        _aesgcm(b"\0" * 32)
        return True
    except CryptoUnavailable:
        return False


def seal(key: bytes, plaintext: bytes, aad: bytes = b"") -> bytes:
    """Return nonce || ciphertext || tag."""
    nonce = os.urandom(NONCE_LEN)
    return nonce + _aesgcm(key).encrypt(nonce, plaintext, aad)


def open_sealed(key: bytes, blob: bytes, aad: bytes = b"") -> bytes:
    if len(blob) < NONCE_LEN + TAG_LEN:
        raise DecryptError("frame too short")
    nonce, body = blob[:NONCE_LEN], blob[NONCE_LEN:]
    try:
        return _aesgcm(key).decrypt(nonce, body, aad)
    except CryptoUnavailable:
        raise
    except Exception as exc:
        raise DecryptError("authentication failed (wrong pairing secret?)") from exc
