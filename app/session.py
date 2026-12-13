"""Session string helpers: accept a GramJS StringSession and turn it into Telethon's."""
from __future__ import annotations

import base64
import ipaddress
import struct


def gramjs_to_telethon(s: str) -> str:
    body = s[1:] if s.startswith("1") else s
    alt = b"-_" if ("-" in body or "_" in body) else None
    raw = base64.b64decode(body + "=" * (-len(body) % 4), altchars=alt)
    dc_id = raw[0]
    (addr_len,) = struct.unpack(">H", raw[1:3])
    addr = raw[3:3 + addr_len].decode()
    (port,) = struct.unpack(">H", raw[3 + addr_len:5 + addr_len])
    key = raw[5 + addr_len:]
    if len(key) != 256:
        raise ValueError("not a GramJS session")
    ip = ipaddress.ip_address(addr).packed
    packed = struct.pack(f">B{len(ip)}sH256s", dc_id, ip, port, key)
    return "1" + base64.urlsafe_b64encode(packed).decode("ascii")


def to_telethon(s: str) -> str:
    """Telethon strings decode to 263/275 bytes; anything else we try as GramJS."""
    body = s[1:]
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
        if len(raw) in (263, 275):
            return s
    except Exception:
        pass
    return gramjs_to_telethon(s)
