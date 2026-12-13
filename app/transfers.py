"""Transfers to another Altyn wallet (by phone). Every transfer waits for the host's button.

Flow: API creates a pending transfer -> the bot asks the account owner [Confirm] [Reject]
-> on Confirm: mini-app form /altyn-processing/api/transfer/start/ is opened and submitted
with {phone, amount}. A pending transfer expires after CONFIRM_TTL seconds.
"""
from __future__ import annotations

import json
import logging
import re
import time
from decimal import Decimal, InvalidOperation

from .miniapp import MiniApp

log = logging.getLogger("altyn.transfers")

CONFIRM_TTL = 15 * 60
START = "/altyn-processing/api/transfer/start/"


def normalize_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw)
    if not raw.strip().startswith("+"):  # Russian local forms: 8XXXXXXXXXX or XXXXXXXXXX
        if len(digits) == 11 and digits[0] == "8":
            digits = "7" + digits[1:]
        elif len(digits) == 10:
            digits = "7" + digits
    if not re.fullmatch(r"\d{10,15}", digits):
        raise ValueError("phone: +7XXXXXXXXXX")
    return "+" + digits


def normalize_amount(raw) -> str:
    try:
        a = Decimal(str(raw).replace(",", ".")).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise ValueError("amount: number of rubles")
    if a <= 0:
        raise ValueError("amount must be positive")
    return str(a)


def public(t: dict) -> dict:
    res = json.loads(t["result"]) if t.get("result") else None
    return {"id": t["id"], "phone": t["phone"], "amount": t["amount"], "status": t["status"],
            "created_at": t["created_at"], "updated_at": t["updated_at"], "result": res}


class Transfers:
    def __init__(self, db, miniapp: MiniApp, notify):
        self.db, self.miniapp, self.notify = db, miniapp, notify

    async def request(self, phone: str, amount) -> dict:
        phone, amount = normalize_phone(phone), normalize_amount(amount)
        tid = self.db.add_transfer(phone, amount)
        await self.notify(
            f"Запрос перевода #{tid}: {amount} ₽ на Алтын {phone}.\n"
            f"Без подтверждения деньги не уйдут; запрос сгорит через {CONFIRM_TTL // 60} мин.",
            [("Подтвердить", f"trok:{tid}"), ("Отклонить", f"trno:{tid}")])
        return public(self.db.transfer(tid))

    async def reject(self, arg: str) -> str:
        tid = int(arg)
        if self.db.set_transfer(tid, "rejected", expect="pending"):
            return f"Перевод #{tid} отклонён."
        return f"Перевод #{tid} уже не ждёт решения."

    async def confirm(self, arg: str) -> str:
        tid = int(arg)
        t = self.db.transfer(tid)
        if not t:
            return f"Перевода #{tid} нет."
        if t["status"] == "pending" and time.time() - t["created_at"] > CONFIRM_TTL:
            self.db.set_transfer(tid, "expired", expect="pending")
            return f"Перевод #{tid} просрочен, не отправлен."
        if not self.db.set_transfer(tid, "confirmed", expect="pending"):
            return f"Перевод #{tid} уже не ждёт решения ({t['status']})."
        try:
            form = await self.miniapp._req("POST", START, json={})
            schema = form.get("data", {})
            submit_url = schema.get("submit", {}).get("path") or "/altyn-processing/api/transfer/submit/"
            props = schema.get("json_schema", {}).get("properties", {})
            body = {"phone": t["phone"], "amount": float(t["amount"])}
            wallet = props.get("altyn_wallet", {}).get("default")
            if wallet is not None:
                body["altyn_wallet"] = wallet
            res = await self.miniapp._req("POST", submit_url, json=body)
        except Exception as e:
            self.db.set_transfer(tid, "failed", json.dumps({"error": str(e)}, ensure_ascii=False))
            log.warning("transfer %s failed: %s", tid, e)
            return f"Перевод #{tid} не прошёл: {e}"
        # The next step's shape is not fully known yet: a new form means more input is needed.
        nxt = res.get("data", {}).get("json_schema") if isinstance(res, dict) and res.get("type") == "form" else None
        status = "needs_step" if nxt else "submitted"
        self.db.set_transfer(tid, status, json.dumps(res, ensure_ascii=False))
        if nxt:
            fields = ", ".join(f"{k} ({v.get('title', '')})" for k, v in nxt.get("properties", {}).items())
            return f"Перевод #{tid}: мини-апп просит ещё шаг: {nxt.get('title', '')}. Поля: {fields}"
        return f"Перевод #{tid} отправлен: {t['amount']} ₽ → {t['phone']}."
