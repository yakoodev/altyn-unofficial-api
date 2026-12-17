"""The PIN must survive a refusal that is not about the PIN, and must not be retried when it is."""
import asyncio

import httpx
import pytest

from app import miniapp as mod
from app.db import DB


def make(tmp_path, monkeypatch, answers, attempts):
    """answers: verify-pin status codes in turn; attempts: pin-status counters in turn."""
    told, asked = [], []

    async def notify(text, buttons=None):
        told.append(text)

    def handler(request):
        if request.url.path.endswith("/pin-status/"):
            n = attempts.pop(0) if len(attempts) > 1 else attempts[0]
            return httpx.Response(200, json={"pin_enabled": True, "pin_verified": False, "pin_remaining_attempts": n})
        asked.append(1)
        return httpx.Response(answers.pop(0), json={"detail": "x"})

    monkeypatch.setattr(mod, "notify", notify)
    m = mod.MiniApp(DB(tmp_path / "t.sqlite3"), None)
    m.http = httpx.AsyncClient(base_url="http://altyn.test", transport=httpx.MockTransport(handler))
    m.set_pin("4321")
    return m, told, asked


def verify(m):
    asyncio.run(m.verify_pin("session"))


def test_altyn_outage_is_waited_out(tmp_path, monkeypatch):
    m, told, asked = make(tmp_path, monkeypatch, [400, 400, 200], [5])
    for n, pause in ((1, 300), (2, 1800)):
        with pytest.raises(mod.MiniAppError) as e:
            verify(m)
        assert not isinstance(e.value, mod.PinProblem)
        assert m.state == "error" and m.get_pin() == "4321" and len(told) == 1 and len(asked) == n
        assert pause - 5 < m._retry_at - mod.time.time() <= pause
        with pytest.raises(mod.MiniAppError):  # during the pause Altyn is not asked at all
            asyncio.run(m.login())
        assert len(asked) == n
    verify(m)
    assert m.state == "ok" and m._pin_refusals == 0


def test_wrong_pin_stops_with_two_attempts_left(tmp_path, monkeypatch):
    m, told, asked = make(tmp_path, monkeypatch, [400] * 9, [5, 4, 4, 3, 3, 2])
    for _ in range(3):
        with pytest.raises(mod.MiniAppError) as e:
            verify(m)
    assert isinstance(e.value, mod.PinProblem)
    assert m.state == "need_pin" and m.get_pin() is None and len(asked) == 3 and len(told) == 2


def test_retries_end_even_if_attempts_are_not_counted(tmp_path, monkeypatch):
    m, told, asked = make(tmp_path, monkeypatch, [403] * 9, [5])
    for _ in range(4):
        with pytest.raises(mod.MiniAppError):
            verify(m)
    assert m.state == "need_pin" and m.get_pin() is None and len(told) == 2


def test_new_pin_is_tried_at_once(tmp_path, monkeypatch):
    m, told, asked = make(tmp_path, monkeypatch, [400, 200], [5, 4])
    with pytest.raises(mod.MiniAppError):
        verify(m)
    m.set_pin("8765")
    assert m._retry_at == 0 and m._pin_refusals == 0


def test_last_attempt_is_never_spent(tmp_path, monkeypatch):
    m, told, asked = make(tmp_path, monkeypatch, [200], [1])
    with pytest.raises(mod.PinProblem):
        verify(m)
    assert not asked
