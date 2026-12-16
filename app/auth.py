"""Bearer-key check with scopes and a ban on brute force:
5 wrong keys in 10 minutes -> IP banned for 15 minutes. A request without a key is refused
but not counted: it guesses nothing, and a ban would lock out a valid key on the same IP."""
from __future__ import annotations

import hmac
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

from .config import settings

FAIL_LIMIT = 5
FAIL_WINDOW = 600
BAN_SECONDS = 900

_fails: dict[str, deque[float]] = defaultdict(deque)
_banned_until: dict[str, float] = {}


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "?"


def _scopes_for(token: str) -> set[str] | None:
    for key, scopes in settings.keys.items():
        if hmac.compare_digest(token, key):
            return scopes
    return None


def require(scope: str = "read"):
    async def dep(request: Request) -> set[str]:
        ip = _client_ip(request)
        now = time.monotonic()
        if _banned_until.get(ip, 0) > now:
            raise HTTPException(429, "banned")

        header = request.headers.get("authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        scopes = _scopes_for(token) if token else None
        if scopes is not None:
            if scope not in scopes:
                raise HTTPException(403, f"key lacks scope '{scope}'")
            return scopes
        if not token:
            raise HTTPException(401, "bad key")

        q = _fails[ip]
        q.append(now)
        while q and now - q[0] > FAIL_WINDOW:
            q.popleft()
        if len(q) >= FAIL_LIMIT:
            _banned_until[ip] = now + BAN_SECONDS
            q.clear()
        raise HTTPException(401, "bad key")

    return dep


require_key = require("read")
