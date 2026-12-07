"""Signed references and one-time codes.

A reply by email carries a reference that only the message we sent contains, so
a stranger who guesses a request id still cannot answer it. Codes that verify an
address are stored hashed and expire quickly.
"""

import hashlib
import hmac
import os
import secrets
import threading

from backend.settings import data_dir

_lock = threading.Lock()
_key: bytes | None = None


def _secret() -> bytes:
    global _key
    with _lock:
        if _key is None:
            path = data_dir() / "notify_secret"
            try:
                _key = bytes.fromhex(path.read_text().strip())
            except (FileNotFoundError, ValueError):
                _key = secrets.token_bytes(32)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w") as handle:
                    handle.write(_key.hex())
        return _key


def sign(*parts: str, size: int = 16) -> str:
    return hmac.new(_secret(), "\x1f".join(parts).encode(), hashlib.sha256).hexdigest()[:size]


def check(signature: str, *parts: str, size: int = 16) -> bool:
    return hmac.compare_digest(signature.lower(), sign(*parts, size=size))


def new_code() -> str:
    return f"{secrets.randbelow(10**6):06d}"


def hash_code(username: str, channel: str, address: str, code: str) -> str:
    return sign("code", username, channel, address, code, size=40)
