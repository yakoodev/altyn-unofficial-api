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
