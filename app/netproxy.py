"""Proxy URL -> Telethon proxy tuple (socks5 or http CONNECT)."""
from __future__ import annotations

from urllib.parse import urlparse


def telethon_proxy(url: str):
    if not url:
        return None
    u = urlparse(url)
    kind = "http" if u.scheme in ("http", "https") else "socks5"
    return (kind, u.hostname, u.port, True, u.username, u.password)
