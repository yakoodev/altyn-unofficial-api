"""At-rest encryption for PIN, card requisites and personal data (AES-256-GCM).

Key: SECRET_KEY in .env, 32 bytes base64. A stolen database without the key gives nothing.
Format: base64(nonce).base64(ciphertext+tag)
"""
from __future__ import annotations

import base64
import json
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import settings


def _key() -> bytes:
    key = base64.b64decode(settings.secret_key)
    if len(key) != 32:
        raise ValueError("SECRET_KEY must be 32 bytes, base64")
    return key


def seal(obj) -> str:
    nonce = os.urandom(12)
    ct = AESGCM(_key()).encrypt(nonce, json.dumps(obj, ensure_ascii=False).encode(), None)
    return base64.b64encode(nonce).decode() + "." + base64.b64encode(ct).decode()


def unseal(s: str):
    n, c = s.split(".", 1)
    return json.loads(AESGCM(_key()).decrypt(base64.b64decode(n), base64.b64decode(c), None))
