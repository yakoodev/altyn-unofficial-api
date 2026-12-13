"""The instance's own bot (Bot API): messages and buttons for the account owner, and commands.

Only the owner's chat (NOTIFY_CHAT_ID) is served. Until it is set, the bot accepts exactly one
`/start <code>` with the one-time code printed by the setup wizard (BOT_CLAIM_CODE) and stores
that chat as the owner's.

Commands:
  /pin 1234      mini-app PIN (the message is deleted right away)
  /phone +65...  phone for purchases with the foreign card (deleted right away)
  /status        state of Telegram, the mini-app and the version
  /card          re-read card requisites (shows only the last 4 digits)
  /update        check for a new release now
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Awaitable, Callable

import httpx

from .config import settings

log = logging.getLogger("altyn.bot")

Handler = Callable[[str], Awaitable[str | None]]

_owner_chat: int = settings.notify_chat_id
_db = None  # set by attach_db(); keeps the claimed chat id across restarts


def attach_db(db) -> None:
    global _db, _owner_chat
    _db = db
    if not _owner_chat:
        _owner_chat = int(db.get("owner_chat_id", "0") or 0)


def _client(timeout: float = 15) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, proxy=settings.tg_proxy or None)


def _api(method: str) -> str:
    return f"https://api.telegram.org/bot{settings.notify_bot_token}/{method}"


def enabled() -> bool:
    return bool(settings.notify_bot_token and _owner_chat)


async def _call(method: str, payload: dict) -> dict:
    async with _client() as c:
        r = await c.post(_api(method), json=payload)
        return r.json()


async def notify(text: str, buttons: list[tuple[str, str]] | None = None) -> int | None:
    """Send to the owner. buttons: [(label, callback_data)] in one row. Returns message_id."""
    if not enabled():
        log.info("notify (bot off): %s", text)
        return None
    payload: dict = {"chat_id": _owner_chat, "text": text, "disable_web_page_preview": True}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in buttons]]}
    try:
        res = await _call("sendMessage", payload)
        return res.get("result", {}).get("message_id")
    except Exception as e:
        log.warning("notify failed: %s", e)
        return None


async def _drop_buttons(message_id: int, note: str | None = None) -> None:
    try:
        await _call("editMessageReplyMarkup", {"chat_id": _owner_chat, "message_id": message_id,
                                               "reply_markup": {"inline_keyboard": []}})
        if note:
            await _call("sendMessage", {"chat_id": _owner_chat, "text": note,
                                        "reply_parameters": {"message_id": message_id}})
    except Exception as e:
        log.warning("drop buttons: %s", e)


async def bot_loop(commands: dict[str, Handler], callbacks: dict[str, Handler], on_claim=None) -> None:
    """Long-poll getUpdates. Commands from the owner's chat go to commands[cmd](arg);
    button presses with data "prefix:arg" go to callbacks[prefix](arg)."""
    global _owner_chat
    if not settings.notify_bot_token:
        return
    offset = 0
    async with _client(timeout=70) as c:
        while True:
            try:
                r = await c.get(_api("getUpdates"), params={
                    "timeout": 50, "offset": offset,
                    "allowed_updates": json.dumps(["message", "callback_query"])})
                for upd in r.json().get("result", []):
                    offset = upd["update_id"] + 1
                    if "callback_query" in upd:  # in a task: a slow handler must not stall polling
                        asyncio.create_task(_on_callback(upd["callback_query"], callbacks))
                        continue
                    msg = upd.get("message") or {}
                    chat = msg.get("chat", {}).get("id")
                    text = (msg.get("text") or "").strip()
                    if not _owner_chat:
                        if await _try_claim(chat, text) and on_claim:
                            asyncio.create_task(on_claim())
                        continue
                    if chat != _owner_chat or not text.startswith("/"):
                        continue
                    cmd, _, arg = text.partition(" ")
                    cmd = cmd.split("@")[0].lower()
                    if cmd in ("/pin", "/phone"):  # secrets: don't keep them in the chat
                        await _call("deleteMessage", {"chat_id": chat, "message_id": msg["message_id"]})
                    h = commands.get(cmd)
                    reply = await h(arg.strip()) if h else (
                        "Команды: /status, /pin 1234, /phone +65…, /card, /update")
                    if reply:
                        await notify(reply)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("bot loop: %s", e)
                await asyncio.sleep(5)


async def _try_claim(chat: int | None, text: str) -> bool:
    global _owner_chat
    code = settings.bot_claim_code
    if not chat or not code or text.strip() != f"/start {code}":
        return False
    _owner_chat = chat
    if _db is not None:
        _db.set("owner_chat_id", str(chat))
    await notify("Готово: этот чат привязан как чат хозяина аккаунта. /status — состояние сервиса.")
    log.info("owner chat claimed")
    return True


async def _on_callback(q: dict, callbacks: dict[str, Handler]) -> None:
    chat = q.get("message", {}).get("chat", {}).get("id")
    try:
        await _call("answerCallbackQuery", {"callback_query_id": q["id"]})
    except Exception:
        pass
    if chat != _owner_chat:
        return
    prefix, _, arg = (q.get("data") or "").partition(":")
    h = callbacks.get(prefix)
    if not h:
        return
    try:
        note = await h(arg)
    except Exception as e:
        log.warning("callback %s failed: %s", prefix, e)
        note = f"Ошибка: {e}"
    await _drop_buttons(q["message"]["message_id"], note)
