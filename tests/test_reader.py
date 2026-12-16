"""Reader survives a network that is down at start and tells the owner about long outages."""
import asyncio

import pytest

from app import reader as rmod


class FakeClient:
    def __init__(self, fail_connects):
        self.fail = fail_connects
        self.connected = False
        self.handlers = 0

    async def connect(self):
        if self.fail:
            self.fail -= 1
            raise ConnectionError("proxy not up yet")
        self.connected = True

    def is_connected(self):
        return self.connected

    async def is_user_authorized(self):
        return True

    def add_event_handler(self, *a):
        self.handlers += 1


@pytest.fixture
def reader(tmp_path, monkeypatch):
    from app.db import DB
    sent = []

    async def fake_notify(text, buttons=None):
        sent.append(text)
        return 1

    async def no_sleep(_):
        return None

    monkeypatch.setattr(rmod, "notify", fake_notify)
    monkeypatch.setattr(rmod, "to_telethon", lambda s: "")
    monkeypatch.setattr(rmod.asyncio, "sleep", no_sleep)
    r = rmod.Reader(DB(tmp_path / "t.db"))
    r.sent = sent
    return r


def test_start_retries_until_network_is_up(reader, monkeypatch):
    client = FakeClient(fail_connects=2)
    reader.client = client

    async def bot(self):
        return type("B", (), {"user_id": 1})()

    async def nothing(self):
        return None

    monkeypatch.setattr(rmod.Reader, "_resolve_bot", bot)
    monkeypatch.setattr(rmod.Reader, "catch_up", nothing)
    monkeypatch.setattr(rmod.asyncio, "create_task", lambda c: c.close())
    asyncio.run(reader.start())
    assert reader.state == "connected" and client.handlers == 2


def test_long_outage_alerts_once_and_recovers(reader, monkeypatch):
    reader.client = FakeClient(fail_connects=0)
    reader.client.connected = True
    state = {"fail": True}

    async def catch_up(self):
        if state["fail"]:
            raise ConnectionError("down")

    monkeypatch.setattr(rmod.Reader, "catch_up", catch_up)
    reader.last_ok -= rmod.OUTAGE_ALERT + 1
    asyncio.run(reader._sync())
    asyncio.run(reader._sync())
    assert reader.state == "error" and len(reader.sent) == 1 and "Нет связи" in reader.sent[0]
    state["fail"] = False
    asyncio.run(reader._sync())
    assert reader.state == "connected" and "восстановлена" in reader.sent[-1]


def test_unknown_format_alerts_owner_once(reader):
    import datetime as dt
    now = dt.datetime.now(dt.timezone.utc)
    msg = lambda i, t: type("M", (), {"message": t, "date": now, "id": i})()
    asyncio.run(reader._apply(msg(1, "Привет! У нас новая акция")))
    asyncio.run(reader._apply(msg(2, "Ещё одна новость")))
    assert len(reader.sent) == 1 and "Новый формат" in reader.sent[0]
    old = type("M", (), {"message": "старое", "date": now - dt.timedelta(days=3), "id": 3})()
    reader.format_alert_at = 0
    asyncio.run(reader._apply(old))
    assert len(reader.sent) == 1  # history read on first start is not reported


def test_message_lost_before_a_live_one_is_still_read(reader):
    """Live delivery of #3 must not hide #2, which was lost while the link was down."""
    import datetime as dt
    now = dt.datetime.now(dt.timezone.utc)
    text = lambda n, bal: f"−{n} ₽ (1 USD) · SHOP{n}\nПокупка · Карта ··1111 · Доступно {bal} ₽"
    chat = [type("M", (), {"message": text(i, 1000 - i), "date": now, "id": i})() for i in (1, 2, 3)]

    class Client:
        def iter_messages(self, bot, min_id, limit):
            async def gen():
                for m in reversed(self.visible):
                    if m.id > min_id:
                        yield m
            return gen()

    reader.client = Client()
    reader.client.visible = chat[:1]
    asyncio.run(reader.catch_up())
    asyncio.run(reader._on_message(type("E", (), {"message": chat[2]})()))
    reader.client.visible = chat
    asyncio.run(reader.catch_up())
    assert [o["msg_id"] for o in reader.db.operations(10, None)] == [3, 2, 1]
    asyncio.run(reader._on_message(type("E", (), {"message": chat[0]})()))  # edited old message
    assert reader.db.get("balance_kop") == str(997 * 100) and reader.db.get("last_msg_id") == "3"
