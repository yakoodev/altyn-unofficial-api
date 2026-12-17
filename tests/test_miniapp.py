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


def test_wrong_pin_is_dropped(tmp_path, monkeypatch):
    m, told, asked = make(tmp_path, monkeypatch, [400], [5, 4])
    with pytest.raises(mod.PinProblem):
        verify(m)
    assert m.state == "need_pin" and m.get_pin() is None and len(told) == 1 and len(asked) == 1


def test_refusal_without_a_spent_attempt_keeps_the_pin(tmp_path, monkeypatch):
    m, told, asked = make(tmp_path, monkeypatch, [429, 200], [5])
    with pytest.raises(mod.MiniAppError) as e:
        verify(m)
    assert not isinstance(e.value, mod.PinProblem)
    assert m.state == "error" and m.get_pin() == "4321" and not told
    verify(m)
    assert m.state == "ok"


def test_three_refusals_in_a_row_stop_the_retries(tmp_path, monkeypatch):
    m, told, asked = make(tmp_path, monkeypatch, [403, 403, 403], [5])
    for _ in range(3):
        with pytest.raises(mod.MiniAppError):
            verify(m)
    assert m.state == "need_pin" and m.get_pin() is None and len(told) == 1


def test_last_attempt_is_never_spent(tmp_path, monkeypatch):
    m, told, asked = make(tmp_path, monkeypatch, [200], [1])
    with pytest.raises(mod.PinProblem):
        verify(m)
    assert not asked
