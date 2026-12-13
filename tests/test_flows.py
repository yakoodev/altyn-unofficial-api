import asyncio
import os
import tempfile
from pathlib import Path

import pytest

from app.db import DB
from app.transfers import Transfers, normalize_amount, normalize_phone
from app.updater import _ver


def test_phone_amount():
    assert normalize_phone("8 (912) 345-67-89") == "+79123456789"
    assert normalize_phone("+65 1234 5678") == "+6512345678"
    assert normalize_amount("10,5") == "10.50"
    with pytest.raises(ValueError):
        normalize_amount("-1")
    with pytest.raises(ValueError):
        normalize_phone("123")


def test_versions():
    assert _ver("v1.2.3") == (1, 2, 3)
    assert _ver("v0.10.0") > _ver("v0.9.9")
    assert _ver("latest") is None


def _confirm_form(amount=10.0):
    d = lambda v: {"default": v}  # noqa: E731
    return {"type": "form", "data": {
        "json_schema": {"title": "Подтверждение", "properties": {
            "phone": d("+7 912 345-67-89"), "name": d("Иван И."), "bank": d("Алтын"),
            "amount_verbose": d(f"{amount:.2f} ₽"), "commission": d("0.00 ₽"), "summary": d(f"{amount:.2f} ₽"),
            "token": d("t"), "commission_quote": d("q"), "amount": d(amount)}},
        "submit": {"path": "/altyn-processing/api/transfer/confirm/"}}}


class FakeMiniApp:
    def __init__(self, preview_amount=10.0):
        self.calls, self.preview_amount = [], preview_amount

    async def _req(self, method, path, **kw):
        self.calls.append((method, path, kw.get("json")))
        if path.endswith("/start/"):
            return {"type": "form", "data": {"json_schema": {"properties": {"altyn_wallet": {"default": "A-1"}}},
                                             "submit": {"path": "/altyn-processing/api/transfer/submit/"}}}
        if path.endswith("/submit/"):
            return _confirm_form(self.preview_amount)
        return {"type": "redirect", "data": {"url": "/status/x"}}

    async def accounts(self):
        return [{"currency": "RUB", "balance": "90.00"}]


def _setup(**kw):
    db = DB(Path(tempfile.mkdtemp()) / "t.sqlite3")
    sent = []

    async def notify(text, buttons=None):
        sent.append((text, buttons))
        return 1

    async def edit(mid, text, buttons=None):
        sent.append(("edit", text))

    m = FakeMiniApp(**kw)
    return db, m, sent, Transfers(db, m, notify, edit)


def test_transfer_preview_then_confirm():
    db, m, sent, tr = _setup()
    t = asyncio.run(tr.request("+79123456789", 10))
    assert t["status"] == "pending" and t["preview"]["recipient_name"] == "Иван И."
    assert [c[1] for c in m.calls] == ["/altyn-processing/api/transfer/start/", "/altyn-processing/api/transfer/submit/"]
    assert m.calls[1][2] == {"phone": "+79123456789", "amount": 10.0, "altyn_wallet": "A-1"}
    assert "Иван И." in sent[0][0] and "Ждёт" in sent[0][0]
    assert sent[0][1] == [("✅ Подтвердить", f"trok:{t['id']}"), ("❌ Отклонить", f"trno:{t['id']}")]
    asyncio.run(tr.confirm(str(t["id"])))
    assert db.transfer(t["id"])["status"] == "submitted"
    assert m.calls[2][1] == "/altyn-processing/api/transfer/confirm/" and m.calls[2][2]["commission_quote"] == "q"
    edits = [x[1] for x in sent if x[0] == "edit"]
    assert "Отправляю" in edits[0] and "Отправлен" in edits[-1] and "90 ₽" in edits[-1]
    asyncio.run(tr.confirm(str(t["id"])))  # a second press does nothing
    assert len(m.calls) == 3


def test_transfer_reject_never_confirms():
    db, m, sent, tr = _setup(preview_amount=5.0)
    t = asyncio.run(tr.request("+79123456789", "5"))
    asyncio.run(tr.reject(str(t["id"])))
    asyncio.run(tr.confirm(str(t["id"])))
    assert db.transfer(t["id"])["status"] == "rejected"
    assert not any(c[1].endswith("/confirm/") for c in m.calls)


def test_transfer_amount_mismatch_fails():
    db, m, sent, tr = _setup(preview_amount=99.0)
    t = asyncio.run(tr.request("+79123456789", 10))
    assert t["status"] == "failed" and "Не прошёл" in sent[0][0] and sent[0][1] is None


def test_transfer_expires():
    db, m, sent, tr = _setup()
    t = asyncio.run(tr.request("+79123456789", 10))
    db.conn.execute("UPDATE transfers SET created_at = created_at - 3600 WHERE id=?", (t["id"],))
    asyncio.run(tr.confirm(str(t["id"])))
    assert db.transfer(t["id"])["status"] == "expired"
    assert not any(c[1].endswith("/confirm/") for c in m.calls)


def test_fmt():
    from app.fmt import err_text, rub
    from app.miniapp import MiniAppError
    assert rub("19100.54") == "19 100,54 ₽" and rub(100) == "100 ₽" and rub(-5.5) == "−5,50 ₽"
    assert err_text(MiniAppError(400, {"detail": "Недостаточно <средств>"})) == "Недостаточно &lt;средств&gt;"
    assert err_text(MiniAppError(400, {"phone": ["Не найден"]})) == "phone: Не найден"
