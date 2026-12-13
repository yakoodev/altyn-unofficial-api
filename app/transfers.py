"""Transfers to another Altyn wallet (by phone). Every transfer waits for the host's button.

Flow (as the mini-app does it):
1. API request -> form /transfer/start/ is opened and submitted with {phone, amount}. This only
   builds a preview: the mini-app answers with a "Подтверждение" form (recipient name, fee, total).
2. The bot shows that preview to the account owner with [Confirm] [Reject].
3. Confirm -> the preview form is submitted as is to /transfer/confirm/: this moves the money.
A pending transfer expires after CONFIRM_TTL seconds (the preview token expires too).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from decimal import Decimal, InvalidOperation

from .fmt import err_text, esc, now, rub, when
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


STATUS = {
    "pending": "⏳ <b>Ждёт твоего подтверждения</b>",
    "confirmed": "🔄 <b>Отправляю…</b>",
    "submitted": "✅ <b>Отправлен</b>",
    "rejected": "❌ <b>Отклонён</b>, деньги не ушли",
    "expired": "⌛ <b>Сгорел</b>: не подтверждён за {ttl} мин, деньги не ушли",
    "failed": "⚠️ <b>Не прошёл</b>",
    "needs_step": "❓ <b>Мини-апп просит ещё шаг</b>: проверь историю в приложении",
}


class Transfers:
    def __init__(self, db, miniapp: MiniApp, notify, edit=None):
        self.db, self.miniapp, self.notify = db, miniapp, notify
        self.edit = edit or (lambda *a, **k: asyncio.sleep(0))

    # --- the bot message ------------------------------------------------------
    def _preview(self, tid: int) -> dict:
        raw = self.db.get(f"trprev:{tid}")
        return json.loads(raw) if raw else {}

    def render(self, tid: int, note: str = "") -> str:
        t = self.db.transfer(tid)
        v = self._preview(tid)
        lines = [f"💸 <b>Перевод #{tid}</b> на Алтын · {when(t['created_at'])}"]
        if v.get("recipient_name"):
            lines.append(f"Получатель: <b>{esc(v['recipient_name'])}</b>")
        lines.append(f"Телефон: <code>{esc(v.get('recipient_phone') or t['phone'])}</code>")
        if v:
            lines.append(f"Сумма: <b>{rub(t['amount'])}</b> · комиссия {esc(v.get('commission'))} · "
                         f"итого <b>{esc(v.get('total'))}</b>")
        else:
            lines.append(f"Сумма: <b>{rub(t['amount'])}</b>")
        status = STATUS.get(t["status"], esc(t["status"])).format(ttl=CONFIRM_TTL // 60)
        lines += ["", f"{status} · {now()}"]
        if note:
            lines.append(note)
        return "\n".join(lines)

    async def _show(self, tid: int, note: str = "") -> None:
        mid = self.db.get(f"trmsg:{tid}")
        await self.edit(int(mid) if mid else None, self.render(tid, note))

    # --- flow ---------------------------------------------------------------
    async def _make_preview(self, phone: str, amount: str) -> dict:
        form = await self.miniapp._req("POST", START, json={})
        body = {"phone": phone, "amount": float(amount)}
        wallet = _props(form).get("altyn_wallet", {}).get("default")
        if wallet is not None:
            body["altyn_wallet"] = wallet
        res = await self.miniapp._req("POST", _submit_path(form, SUBMIT), json=body)
        p = _props(res) if isinstance(res, dict) and res.get("type") == "form" else {}
        if "commission_quote" not in p or "token" not in p:
            raise ValueError(f"мини-апп не показал экран подтверждения: {str(res)[:300]}")
        if Decimal(str(p.get("amount", {}).get("default"))) != Decimal(amount):
            raise ValueError("мини-апп показал другую сумму")
        return res

    async def request(self, phone: str, amount) -> dict:
        phone, amount = normalize_phone(phone), normalize_amount(amount)
        tid = self.db.add_transfer(phone, amount)
        try:
            form = await self._make_preview(phone, amount)
        except Exception as e:
            reason = err_text(e)
            self.db.set_transfer(tid, "failed", json.dumps({"error": reason}, ensure_ascii=False))
            log.warning("transfer %s preview failed: %s", tid, reason)
            await self.notify(self.render(tid, f"Причина: {reason}"))
            return public(self.db.transfer(tid))
        self.db.set(f"trprev:{tid}", json.dumps(preview_of(form), ensure_ascii=False))
        self.db.set_transfer(tid, "pending", json.dumps(form, ensure_ascii=False))
        mid = await self.notify(
            self.render(tid, f"Без твоей кнопки деньги не уйдут. Запрос сгорит через {CONFIRM_TTL // 60} мин."),
            [("✅ Подтвердить", f"trok:{tid}"), ("❌ Отклонить", f"trno:{tid}")])
        if mid:
            self.db.set(f"trmsg:{tid}", str(mid))
        return public(self.db.transfer(tid))

    async def reject(self, arg: str, _mid: int = 0) -> None:
        tid = int(arg)
        self.db.set_transfer(tid, "rejected", expect="pending")
        await self._show(tid)

    def _expired(self, t: dict) -> bool:
        return t["status"] == "pending" and time.time() - t["created_at"] > CONFIRM_TTL

    async def confirm(self, arg: str, _mid: int = 0) -> None:
        tid = int(arg)
        t = self.db.transfer(tid)
        if not t:
            return
        if self._expired(t):
            self.db.set_transfer(tid, "expired", expect="pending")
            await self._show(tid)
            return
        if not self.db.set_transfer(tid, "confirmed", expect="pending"):
            await self._show(tid)  # already decided: just show the current state
            return
        await self._show(tid)
        form = json.loads(t["result"])
        body = {k: v.get("default") for k, v in _props(form).items()}
        try:
            res = await self.miniapp._req("POST", _submit_path(form, CONFIRM), json=body)
        except Exception as e:
            reason = err_text(e)
            self.db.set_transfer(tid, "failed", json.dumps({"error": reason}, ensure_ascii=False))
            log.warning("transfer %s failed: %s", tid, reason)
            await self._show(tid, f"Причина: {reason}")
            return
        nxt = isinstance(res, dict) and res.get("type") == "form"
        self.db.set_transfer(tid, "needs_step" if nxt else "submitted", json.dumps(res, ensure_ascii=False))
        note = ""
        if not nxt:
            try:
                acc = (await self.miniapp.accounts())[0]
                note = f"Баланс теперь: <b>{rub(acc['balance'])}</b>"
            except Exception:
                pass
        await self._show(tid, note)

    async def expire_loop(self) -> None:
        while True:
            await asyncio.sleep(30)
            for t in self.db.transfers(50, status="pending"):
                if self._expired(t) and self.db.set_transfer(t["id"], "expired", expect="pending"):
                    await self._show(t["id"])
