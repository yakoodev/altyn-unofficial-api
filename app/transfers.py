"""Transfers to another Altyn wallet (by phone). Every transfer waits for the host's button.

Flow (as the mini-app does it):
1. API request -> form /transfer/start/ is opened and submitted with {phone, amount}. This only
   builds a preview: the mini-app answers with a "Подтверждение" form (recipient name, fee, total).
2. The bot shows that preview to the account owner with [Confirm] [Reject].
3. Confirm -> the preview form is submitted as is to /transfer/confirm/: this moves the money.
A pending transfer expires after CONFIRM_TTL seconds (the preview token expires too).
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
SUBMIT = "/altyn-processing/api/transfer/submit/"
CONFIRM = "/altyn-processing/api/transfer/confirm/"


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


def _props(form: dict) -> dict:
    return form.get("data", {}).get("json_schema", {}).get("properties", {})


def _submit_path(form: dict, fallback: str) -> str:
    sub = form.get("data", {}).get("submit", {})
    return sub.get("path") or sub.get("url") or fallback


def preview_of(form: dict) -> dict:
    """Human-readable fields of the mini-app's confirmation form."""
    p = _props(form)
    get = lambda k: p.get(k, {}).get("default")  # noqa: E731
    return {"recipient_name": get("name"), "recipient_phone": get("phone"), "bank": get("bank"),
            "amount": get("amount_verbose"), "commission": get("commission"), "total": get("summary")}


def public(t: dict) -> dict:
    res = json.loads(t["result"]) if t.get("result") else None
    out = {"id": t["id"], "phone": t["phone"], "amount": t["amount"], "status": t["status"],
           "created_at": t["created_at"], "updated_at": t["updated_at"]}
    if isinstance(res, dict) and res.get("type") == "form":
        out["preview"] = preview_of(res)
    elif res is not None:
        out["result"] = res
    return out


class Transfers:
    def __init__(self, db, miniapp: MiniApp, notify):
        self.db, self.miniapp, self.notify = db, miniapp, notify

    async def _preview(self, phone: str, amount: str) -> dict:
        form = await self.miniapp._req("POST", START, json={})
        body = {"phone": phone, "amount": float(amount)}
        wallet = _props(form).get("altyn_wallet", {}).get("default")
        if wallet is not None:
            body["altyn_wallet"] = wallet
        res = await self.miniapp._req("POST", _submit_path(form, SUBMIT), json=body)
        p = _props(res) if isinstance(res, dict) and res.get("type") == "form" else {}
        if "commission_quote" not in p or "token" not in p:
            raise ValueError(f"mini-app did not return a confirmation form: {str(res)[:300]}")
        if Decimal(str(p.get("amount", {}).get("default"))) != Decimal(amount):
            raise ValueError("mini-app preview shows a different amount")
        return res

    async def request(self, phone: str, amount) -> dict:
        phone, amount = normalize_phone(phone), normalize_amount(amount)
        tid = self.db.add_transfer(phone, amount)
        try:
            form = await self._preview(phone, amount)
        except Exception as e:
            self.db.set_transfer(tid, "failed", json.dumps({"error": str(e)}, ensure_ascii=False))
            log.warning("transfer %s preview failed: %s", tid, e)
            return public(self.db.transfer(tid))
        self.db.set_transfer(tid, "pending", json.dumps(form, ensure_ascii=False))
        v = preview_of(form)
        await self.notify(
            f"Запрос перевода #{tid} на Алтын:\n"
            f"Получатель: {v['recipient_name']} ({v['recipient_phone']})\n"
            f"Сумма: {v['amount']}, комиссия: {v['commission']}, итого: {v['total']}\n\n"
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
        form = json.loads(t["result"])
        body = {k: v.get("default") for k, v in _props(form).items()}
        try:
            res = await self.miniapp._req("POST", _submit_path(form, CONFIRM), json=body)
        except Exception as e:
            self.db.set_transfer(tid, "failed", json.dumps({"error": str(e)}, ensure_ascii=False))
            log.warning("transfer %s failed: %s", tid, e)
            return f"Перевод #{tid} не прошёл: {e}"
        nxt = isinstance(res, dict) and res.get("type") == "form"
        self.db.set_transfer(tid, "needs_step" if nxt else "submitted", json.dumps(res, ensure_ascii=False))
        if nxt:
            title = res.get("data", {}).get("json_schema", {}).get("title", "")
            return f"Перевод #{tid}: мини-апп просит ещё шаг «{title}». Деньги, скорее всего, не ушли — проверь историю."
        v = preview_of(form)
        return f"Перевод #{tid} отправлен: {v['total']} → {v['recipient_name']}."
