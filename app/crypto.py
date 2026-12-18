"""Encrypts journal text, Flight plans and AI summaries at rest.

Idea borrowed from the Node build's src/crypto.js (claude_duet's build), which
encrypts the same fields with AES-256-GCM and a key from an env var, refusing to
start in production without one. This uses Fernet (AES-128-CBC + HMAC, from the
`cryptography` package) instead of hand-rolled AES-GCM -- same goal (sensitive
health-adjacent text is never sitting in the database as plain text), simpler
and harder to misuse (no nonce management of our own).
"""
import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

_DEV_KEY_PATH = Path(__file__).resolve().parent.parent / ".dev_data_key"


def _load_key() -> bytes:
    env_key = os.environ.get("SIKE_DATA_KEY")
    if env_key:
        return env_key.encode("utf-8")

    if os.environ.get("SIKE_ENV") == "production":
        raise RuntimeError(
            "SIKE_DATA_KEY is not set. Refusing to start in production without an "
            "encryption key for journal data."
        )

    # Development only: persist a generated key so entries stay readable across
    # restarts, without ever committing a real key to source control.
    if _DEV_KEY_PATH.exists():
        return _DEV_KEY_PATH.read_bytes().strip()

    key = Fernet.generate_key()
    _DEV_KEY_PATH.write_bytes(key)
    print(
        f"[sike] No SIKE_DATA_KEY set -- generated a development-only key at "
        f"{_DEV_KEY_PATH}. Never use this file's key in production."
    )
    return key


_fernet = Fernet(_load_key())


def encrypt(plaintext: str | None) -> str | None:
    if plaintext is None:
        return None
    return _fernet.encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt(token: str | None) -> str | None:
    if token is None:
        return None
    try:
        return _fernet.decrypt(token.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        # Most likely: data written before encryption was added, or under a
        # different key. Fail loud in logs, not by crashing the page.
        return "[unreadable: encrypted under a different key]"
