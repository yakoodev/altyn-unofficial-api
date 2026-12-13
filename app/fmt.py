"""Formatting for bot messages (Telegram HTML)."""
from __future__ import annotations

import html
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from .config import settings


def esc(s: Any) -> str:
    return html.escape("" if s is None else str(s), quote=False)


def rub(amount: Any, sign: bool = False) -> str:
    """19100.54 -> '19 100,54 ₽'."""
    try:
        d = Decimal(str(amount)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return esc(amount)
    s = f"{abs(d):,.2f}".replace(",", " ").replace(".", ",")
    if s.endswith(",00"):
        s = s[:-3]
    pre = ("−" if d < 0 else "+" if sign and d > 0 else "")
    return f"{pre}{s} ₽"


def tz() -> ZoneInfo:
    try:
        return ZoneInfo(settings.timezone)
    except Exception:
        return ZoneInfo("UTC")


def when(v: Any, fmt: str = "%d.%m %H:%M") -> str:
    """Unix time or ISO string -> local time."""
    try:
        if isinstance(v, (int, float)):
            dt = datetime.fromtimestamp(v, timezone.utc)
        else:
            dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        return dt.astimezone(tz()).strftime(fmt)
    except Exception:
        return esc(v)


def now(fmt: str = "%H:%M") -> str:
    return datetime.now(tz()).strftime(fmt)


def err_text(e: Any) -> str:
    """A readable reason from a mini-app error or exception."""
    detail = getattr(e, "detail", None)
    if isinstance(detail, dict):
        for k in ("detail", "message", "error", "non_field_errors"):
            v = detail.get(k)
            if v:
                return esc(v if isinstance(v, str) else "; ".join(map(str, v)) if isinstance(v, list) else v)
        fields = [f"{k}: {v[0] if isinstance(v, list) and v else v}" for k, v in detail.items()]
        if fields:
            return esc("; ".join(fields))
    if isinstance(detail, str) and detail:
        return esc(detail)
    return esc(str(e) or type(e).__name__)
