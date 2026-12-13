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


class FakeMiniApp:
    def __init__(self):
        self.calls = []

    async def _req(self, method, path, **kw):
        self.calls.append((method, path, kw.get("json")))
        if path.endswith("/start/"):
            return {"type": "form", "data": {"json_schema": {"properties": {"altyn_wallet": {"default": "RUB"}}},
                                             "submit": {"path": "/altyn-processing/api/transfer/submit/"}}}
        return {"type": "success", "data": {"id": 1}}


def _setup():
    db = DB(Path(tempfile.mkdtemp()) / "t.sqlite3")
    sent = []

    async def notify(text, buttons=None):
        sent.append((text, buttons))

    m = FakeMiniApp()
    return db, m, sent, Transfers(db, m, notify)


def test_transfer_needs_confirmation():
    db, m, sent, tr = _setup()
    t = asyncio.run(tr.request("+79123456789", 10))
    assert t["status"] == "pending" and m.calls == []          # nothing sent before the button
    assert sent[0][1] == [("Подтвердить", f"trok:{t['id']}"), ("Отклонить", f"trno:{t['id']}")]
    asyncio.run(tr.confirm(str(t["id"])))
    assert db.transfer(t["id"])["status"] == "submitted"
    assert m.calls[1] == ("POST", "/altyn-processing/api/transfer/submit/",
                          {"phone": "+79123456789", "amount": 10.0, "altyn_wallet": "RUB"})
    # a second press does nothing
    asyncio.run(tr.confirm(str(t["id"])))
    assert len(m.calls) == 2


def test_transfer_reject():
    db, m, sent, tr = _setup()
    t = asyncio.run(tr.request("+79123456789", "5"))
    asyncio.run(tr.reject(str(t["id"])))
    asyncio.run(tr.confirm(str(t["id"])))
    assert db.transfer(t["id"])["status"] == "rejected" and m.calls == []
