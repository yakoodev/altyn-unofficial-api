"""Parse the card requisites page (cards-processing.altyn.in/cards/<token>/).

The page is a server-rendered Next.js app: data sits in `self.__next_f.push([1,"..."])`
string chunks (RSC payload). We join the chunks, find the object that holds
`card_number` and return it as a dict.
"""
from __future__ import annotations

import json
import re

_PUSH_RE = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)')


def _rsc_text(html: str) -> str:
    parts = []
    for m in _PUSH_RE.finditer(html):
        parts.append(json.loads('"' + m.group(1) + '"'))
    return "".join(parts) if parts else html


def _object_around(text: str, idx: int) -> str | None:
    """Smallest balanced {...} that contains position idx."""
    depth, start = 0, None
    for i in range(idx, -1, -1):
        c = text[i]
        if c == "}":
            depth += 1
        elif c == "{":
            if depth == 0:
                start = i
                break
            depth -= 1
    if start is None:
        return None
    depth, in_str, esc = 0, False, False
    for j in range(start, len(text)):
        c = text[j]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start:j + 1]
    return None


def parse_card_page(html: str) -> dict:
    text = _rsc_text(html)
    idx = text.find('"card_number"')
    if idx < 0:
        raise ValueError("card_number not found on card page")
    raw = _object_around(text, idx)
    if raw is None:
        raise ValueError("card object not parsable")
    data = json.loads(raw)
    addr = data.get("billing_address") or {}
    exp = str(data.get("expiry_date") or "")
    return {
        "pan": re.sub(r"\D", "", str(data.get("card_number") or "")),
        "expiry": exp,
        "cvv": str(data.get("cvv") or ""),
        "holder": str(data.get("holder_name") or "").strip(),
        "address": {
            "country": addr.get("country"),
            "city": addr.get("city"),
            "addressLine": addr.get("line"),
            "postalCode": addr.get("postal_code"),
        },
    }
