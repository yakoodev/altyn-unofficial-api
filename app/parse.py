"""Parse Altyn Wallet bot notifications into events.

Pure text -> event, no network or storage. Amounts are integer kopecks so
balances add up exactly. Ported from storeforge (packages/core/src/altyn/parse.ts)
with the same formats:

  old:  "Поступление 3 000.00 ₽ ... Доступно: 10 900.79 ₽"
        "Списано 1 068.03 ₽ ... Карта •••• 7951 · BOOTH · 1 200.00 JPY"
  code: "Ваш код подтверждения 3DS: 123456"
  new (since 2026-11-15), signed header line:
        "−1 997,61 ₽ (29,55 SGD) · PAYPAL *235391J8BL"
        "Покупка · Долларовая ··7951 · Доступно 1 591 ₽"
  declined, no money moved:
        "Не прошла: 932,16 ₽ (1 700 JPY) · BOOTH"
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal, Optional

Kind = Literal["deposit", "debit", "code", "balance", "declined"]


@dataclass
class AltynEvent:
    kind: Kind
    amount_kop: Optional[int] = None
    balance_kop: Optional[int] = None
    code: Optional[str] = None
    last4: Optional[str] = None
    merchant: Optional[str] = None
    orig_amount: Optional[float] = None
    orig_currency: Optional[str] = None
    extra: dict = field(default_factory=dict)


BALANCE_RE = re.compile(r"Доступно:?\s*(\d[\d\s.,]*)\s*₽", re.I)
DEPOSIT_RE = re.compile(r"Поступление\s+(\d[\d\s.,]*)\s*₽", re.I)
DEBIT_RE = re.compile(r"Списано\s+(\d[\d\s.,]*)\s*₽", re.I)
CODE_RE = re.compile(r"код подтверждения(?:\s*3DS)?:\s*(\d{4,8})", re.I)
# Fallbacks if Altyn rewords the code message. Digits after a card mask (··7951) don't count.
LOOSE_CODE_RE = re.compile(r"(?:код|code|парол|password|otp)[^\d\n]{0,40}?(?<![·•*\d])(\d{4,8})(?!\d)", re.I)
CODE_WORD_RE = re.compile(r"3-?D-?S|подтвержд|confirm|verif", re.I)
BARE_CODE_RE = re.compile(r"(?:^|[:\n—])[ \t]*(\d{4,8})[ \t]*(?=$|[\n.!])", re.M)
DECLINED_RE = re.compile(r"^\s*Не прош(?:ла|ёл|ло|ли)\b", re.I)
CARD_RE = re.compile(r"Карта\s*[•·*.\s]*?(\d{4})", re.I)
MERCHANT_RE = re.compile(r"Карта\s*[•·*.\s]*?\d{4}\s*·\s*([^·\n]+?)\s*·\s*(\d[\d\s.,]*?)\s*([A-Z]{3})\b")

SIGNED_RE = re.compile(r"^\s*([−\-–+])\s*(\d[\d\s.,]*?)\s*₽")
SIGNED_ORIG_RE = re.compile(r"\(\s*(\d[\d\s.,]*?)\s*([A-Z]{3})\s*\)")
SIGNED_CARD_RE = re.compile(r"··\s*(\d{4})")


def parse_kopecks(raw: str) -> Optional[int]:
    """'3 000.00' / '1 068,03' / '1 539.61' -> kopecks; None if not a number."""
    cleaned = re.sub(r"\s+", "", raw).replace(",", ".", 1)
    if not re.fullmatch(r"\d+(\.\d{1,2})?", cleaned):
        return None
    whole, _, frac = cleaned.partition(".")
    return int(whole) * 100 + int((frac + "00")[:2])


def _debit_details(text: str, ev: AltynEvent) -> None:
    card = CARD_RE.search(text)
    if card:
        ev.last4 = card.group(1)
    m = MERCHANT_RE.search(text)
    if m:
        ev.merchant = m.group(1).strip()
        kop = parse_kopecks(m.group(2))
        if kop:
            ev.orig_amount = kop / 100
            ev.orig_currency = m.group(3)


def _parse_signed(text: str, balance_kop: Optional[int]) -> Optional[AltynEvent]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    head = lines[0] if lines else ""
    sign = SIGNED_RE.search(head)
    if not sign:
        return None
    amount = parse_kopecks(sign.group(2))
    if amount is None:
        return None
    if sign.group(1) == "+":
        return AltynEvent("deposit", amount_kop=amount, balance_kop=balance_kop)

    ev = AltynEvent("debit", amount_kop=amount, balance_kop=balance_kop)
    rest = " ".join(lines[1:])
    orig = SIGNED_ORIG_RE.search(head)
    if orig:
        kop = parse_kopecks(orig.group(1))
        if kop:
            ev.orig_amount = kop / 100
            ev.orig_currency = orig.group(2)
        merchant = re.search(r"\)\s*·\s*(.+)$", head)
        if merchant:
            ev.merchant = merchant.group(1).strip()
        card = SIGNED_CARD_RE.search(rest)
        if card:
            ev.last4 = card.group(1)
    else:
        # Withdrawal/transfer: the operation title opens the second line.
        title = re.sub(r"Доступно.*$", "", rest.split("·")[0], flags=re.I).strip()
        if title:
            ev.merchant = title
    return ev


def parse_altyn_message(text: str) -> Optional[AltynEvent]:
    """Parse one Altyn bot message. None = unknown format: skip it, don't guess.

    Check order is priority: code first (a purchase waits for it), then
    deposit/debit, then a bare balance.
    """
    code = CODE_RE.search(text)
    if code:
        return AltynEvent("code", code=code.group(1))

    if DECLINED_RE.search(text):
        return AltynEvent("declined")  # known and not an operation

    bal = BALANCE_RE.search(text)
    balance_kop = parse_kopecks(bal.group(1)) if bal else None

    dep = DEPOSIT_RE.search(text)
    if dep:
        amount = parse_kopecks(dep.group(1))
        if amount is not None:
            return AltynEvent("deposit", amount_kop=amount, balance_kop=balance_kop)

    deb = DEBIT_RE.search(text)
    if deb:
        amount = parse_kopecks(deb.group(1))
        if amount is not None:
            ev = AltynEvent("debit", amount_kop=amount, balance_kop=balance_kop)
            _debit_details(text, ev)
            return ev

    signed = _parse_signed(text, balance_kop)
    if signed:
        return signed

    # Reworded code message: not an operation, mentions a code/3DS and has 4-8 digits.
    loose = LOOSE_CODE_RE.search(text) or (CODE_WORD_RE.search(text) and BARE_CODE_RE.search(text))
    if loose:
        return AltynEvent("code", code=loose.group(1), extra={"loose": True})

    if balance_kop is not None:
        return AltynEvent("balance", balance_kop=balance_kop)
    return None
