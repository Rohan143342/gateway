"""Cryptographic primitives: API key generation, HMAC-SHA256 hashing, Argon2id passwords, log scrubbing."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from typing import Tuple

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

_PASSWORD_HASHER = PasswordHasher()
_KEY_PATTERN = re.compile(r"sk-gw-[A-Za-z0-9_-]{8,}")


def hash_password(password: str) -> str:
    """Hash a user password with Argon2id."""
    return _PASSWORD_HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a password against its Argon2id hash in constant time."""
    try:
        return _PASSWORD_HASHER.verify(password_hash, password)
    except VerifyMismatchError:
        return False


def generate_api_key(pepper: str) -> Tuple[str, str, bytes]:
    """Generate a new gateway API key: returns (raw_key, key_prefix, hmac_hash_bytes)."""
    prefix_token = secrets.token_hex(4)  # 8 hex chars
    secret_token = secrets.token_urlsafe(32)
    raw_key = f"sk-gw-{prefix_token}{secret_token}"
    key_prefix = raw_key[:14]  # "sk-gw-" + 8 hex chars
    key_hash = hash_api_key(raw_key, pepper)
    return raw_key, key_prefix, key_hash


def hash_api_key(raw_key: str, pepper: str) -> bytes:
    """Compute keyed HMAC-SHA256 digest of an API key."""
    return hmac.new(
        pepper.encode("utf-8"),
        raw_key.encode("utf-8"),
        hashlib.sha256,
    ).digest()


def extract_key_prefix(raw_key: str) -> str:
    """Extract the indexed lookup prefix from a raw API key."""
    return raw_key[:14]


def constant_time_compare(a: bytes, b: bytes) -> bool:
    """Constant-time byte comparison."""
    return hmac.compare_digest(a, b)


def scrub_secrets(text: str) -> str:
    """Redact any gateway API keys from log strings."""
    return _KEY_PATTERN.sub("sk-gw-[REDACTED]", text)


def generate_opaque_token() -> tuple[str, bytes]:
    """Generate a URL-safe random token and its SHA-256 digest for email/session tokens."""
    raw = secrets.token_urlsafe(32)
    digest = hashlib.sha256(raw.encode("utf-8")).digest()
    return raw, digest


def hash_opaque_token(raw_token: str) -> bytes:
    """Hash a raw opaque token with SHA-256."""
    return hashlib.sha256(raw_token.encode("utf-8")).digest()
