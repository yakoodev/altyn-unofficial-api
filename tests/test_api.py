"""The HTTP layer over a real socket: bans and the one-time 3DS code."""
import http.client
import json
import socket
import threading
import time

import pytest
import uvicorn

from app import auth, main
from app.db import DB


@pytest.fixture
def port(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "db", DB(tmp_path / "t.sqlite3"))
    auth._fails.clear()
    auth._banned_until.clear()
    server = uvicorn.Server(uvicorn.Config(main.app, port=0, lifespan="off", log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield server.servers[0].sockets[0].getsockname()[1]
    server.should_exit = True
    thread.join(5)


def get(port, path, key=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", path, headers={"Authorization": f"Bearer {key}"} if key else {})
    r = c.getresponse()
    return r.status, json.loads(r.read())


def test_only_wrong_keys_ban(port):
    assert {get(port, "/balance")[0] for _ in range(10)} == {401}
    assert get(port, "/balance", "readkey")[0] == 200
    assert [get(port, "/balance", "nope")[0] for _ in range(6)] == [401] * 5 + [429]


def test_code_once(port):
    main.db.add_code(1, int(time.time()), "123456")
    assert get(port, "/code", "readkey")[1]["code"] == "123456"
    assert get(port, "/code", "readkey")[1] == {"code": None}


def test_dropped_client_does_not_burn_the_code(port):
    s = socket.create_connection(("127.0.0.1", port))
    s.sendall(b"GET /code?wait=2 HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer readkey\r\n\r\n")
    time.sleep(0.5)
    s.close()
    time.sleep(0.3)
    main.db.add_code(2, int(time.time()), "654321")
    time.sleep(2)  # the abandoned request wakes up here at the latest
    assert get(port, "/code", "readkey")[1]["code"] == "654321"


def test_lost_answer_can_be_repeated_with_the_same_request(port, monkeypatch):
    told = []

    async def notify(text, buttons=None):
        told.append(text)

    monkeypatch.setattr(main, "notify", notify)
    main.db.add_code(3, int(time.time()), "111222")
    ask = "/code?since=0&request=order-1-abc"
    assert get(port, ask, "readkey")[1]["code"] == "111222"
    assert get(port, ask, "readkey")[1]["code"] == "111222"
    assert len(told) == 1
    # anyone else still gets nothing: another request, no request, another key
    assert get(port, "/code?request=order-2-abc", "readkey")[1] == {"code": None}
    assert get(port, "/code", "readkey")[1] == {"code": None}
    assert get(port, ask, "cardkey")[1] == {"code": None}
    # a newer `since` never brings back the old code
    assert get(port, f"/code?since={int(time.time()) + 5}&request=order-1-abc", "readkey")[1] == {"code": None}
    assert get(port, "/code?request=short", "readkey")[0] == 422
    main.db.conn.execute("UPDATE codes SET issued_at = issued_at - 121")
    assert get(port, ask, "readkey")[1] == {"code": None}


def test_code_given_without_request_is_never_repeated(port):
    main.db.add_code(4, int(time.time()), "333444")
    assert get(port, "/code", "readkey")[1]["code"] == "333444"
    assert get(port, "/code?request=order-3-abc", "readkey")[1] == {"code": None}


def test_old_database_gets_the_new_column(tmp_path):
    import sqlite3
    old = sqlite3.connect(tmp_path / "old.sqlite3")
    old.execute("CREATE TABLE codes (msg_id INTEGER PRIMARY KEY, at INTEGER NOT NULL, code TEXT NOT NULL, issued_at INTEGER)")
    old.execute("INSERT INTO codes VALUES (1, 1, '999999', NULL)")
    old.commit()
    old.close()
    for _ in range(2):  # the second start finds the column in place
        db = DB(tmp_path / "old.sqlite3")
    assert db.take_code(0, 10**10, "x")["code"] == "999999" and db.repeat_code(0, 60, "x")["code"] == "999999"


def test_miniapp_connection_drop(port, monkeypatch):
    import asyncio

    import httpx

    calls, fail = [], [1]

    def answer(request):
        calls.append(request.method)
        if len(calls) <= fail[0]:
            raise httpx.ProxyError("500 Unable to connect")
        return httpx.Response(200, json={"results": [{"currency": "RUB", "balance": "5.00"}], "next": None})

    monkeypatch.setattr(main.miniapp, "http", httpx.AsyncClient(
        base_url="http://altyn.test", transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(main.miniapp, "token", "t")
    monkeypatch.setattr(main.miniapp, "_snap", None)
    monkeypatch.setattr(main.miniapp, "_snap_retry_at", 0)
    monkeypatch.setattr(main.miniapp, "_snap_lock", asyncio.Lock())
    status, body = get(port, "/v2/balance", "readkey")
    assert status == 200 and body["accounts"] == [{"currency": "RUB", "balance": 5.0}]
    assert len(calls) == 3  # balance (repeated once) and history
    calls.clear()
    main.miniapp._snap = None
    fail[0] = 99  # still down: a clear 503, not a crash
    assert get(port, "/v2/balance", "readkey") == (503, {"detail": "mini-app unreachable: ProxyError"})
    calls.clear()
    with pytest.raises(httpx.ProxyError):  # a POST may move money: never repeated
        asyncio.run(main.miniapp._send("POST", "/confirm/", json={}))
    assert calls == ["POST"]
