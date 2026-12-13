"""The instance's own bot (Bot API): messages and buttons for the account owner, and commands.

Only the owner's chat (NOTIFY_CHAT_ID) is served. Until it is set, the bot accepts exactly one
`/start <code>` with the one-time code printed by the setup wizard (BOT_CLAIM_CODE) and stores
that chat as the owner's.

Messages are Telegram HTML. Long-lived events (a transfer, an update) are one message that is
edited as the event moves on, so the chat stays a readable log.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Awaitable, Callable, Union

import httpx

from .config import settings

log = logging.getLogger("altyn.bot")

Button = tuple[str, str]                      # (label, callback_data)
Buttons = Union[list[Button], list[list[Button]], None]
Reply = Union[str, tuple[str, Buttons], None]
Command = Callable[[str], Awaitable[Reply]]
Callback = Callable[[str, int], Awaitable[Reply]]  # (arg, message_id) -> optional new message

COMMANDS = [  # shown in Telegram's command menu
    ("status", "Состояние сервиса"),
    ("balance", "Баланс"),
    ("ops", "Последние операции"),
    ("topup", "Адреса для пополнения криптой"),
    ("transfers", "Последние переводы"),
    ("card", "Реквизиты карты (сотрутся через 5 мин)"),
    ("pin", "Задать ПИН мини-аппа: /pin 1234"),
    ("phone", "Телефон для покупок: /phone +65…"),
    ("update", "Проверить обновления"),
    ("help", "Что умеет бот"),
]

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


def _markup(buttons: Buttons) -> dict:
    if not buttons:
        return {"inline_keyboard": []}
    rows = buttons if isinstance(buttons[0], list) else [buttons]
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in rows]}


async def _call(method: str, payload: dict) -> dict:
    async with _client() as c:
        r = await c.post(_api(method), json=payload)
        res = r.json()
    if not res.get("ok") and "message is not modified" not in str(res.get("description")):
        log.warning("%s: %s", method, res.get("description"))
    return res


async def notify(text: str, buttons: Buttons = None) -> int | None:
    """Send an HTML message to the owner. Returns its message_id (None if the bot is off)."""
    if not enabled():
        log.info("notify (bot off): %s", text)
        return None
    payload: dict = {"chat_id": _owner_chat, "text": text, "parse_mode": "HTML",
                     "link_preview_options": {"is_disabled": True}}
    if buttons:
        payload["reply_markup"] = _markup(buttons)
    try:
        res = await _call("sendMessage", payload)
        return res.get("result", {}).get("message_id")
    except Exception as e:
        log.warning("notify failed: %s", e)
        return None


async def edit(message_id: int | None, text: str, buttons: Buttons = None) -> bool:
    """Replace a message's text and buttons (no buttons = remove them)."""
    if not (enabled() and message_id):
        log.info("edit (bot off): %s", text)
        return False
    try:
        res = await _call("editMessageText", {
            "chat_id": _owner_chat, "message_id": message_id, "text": text, "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True}, "reply_markup": _markup(buttons)})
        return bool(res.get("ok"))
    except Exception as e:
        log.warning("edit failed: %s", e)
        return False


async def delete(message_id: int | None) -> None:
    if enabled() and message_id:
        await _delete(_owner_chat, message_id)


async def _delete(chat: int, message_id: int) -> None:
    try:
        await _call("deleteMessage", {"chat_id": chat, "message_id": message_id})
    except Exception:
        pass


async def _send_reply(reply: Reply) -> None:
    if not reply:
        return
    text, buttons = reply if isinstance(reply, tuple) else (reply, None)
    await notify(text, buttons)


async def bot_loop(commands: dict[str, Command], callbacks: dict[str, Callback], on_claim=None) -> None:
    """Long-poll getUpdates. Commands from the owner's chat go to commands[cmd](arg);
    button presses with data "prefix:arg" go to callbacks[prefix](arg, message_id)."""
    global _owner_chat
    if not settings.notify_bot_token:
        return
    try:
        await _call("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in COMMANDS]})
    except Exception as e:
        log.warning("setMyCommands: %s", e)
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
                        asyncio.create_task(_on_callback(upd["callback_query"], callbacks, commands))
                        continue
                    msg = upd.get("message") or {}
                    chat = msg.get("chat", {}).get("id")
                    text = (msg.get("text") or "").strip()
                    if not _owner_chat:
                        if await _try_claim(chat, text) and on_claim:
                            asyncio.create_task(on_claim())
                        continue
                    if chat != _owner_chat:
                        continue
                    asyncio.create_task(_on_command(chat, msg, text, commands))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("bot loop: %s", e)
                await asyncio.sleep(5)


async def _on_command(chat: int, msg: dict, text: str, commands: dict[str, Command]) -> None:
    cmd, _, arg = text.partition(" ")
    cmd = cmd.split("@")[0].lower()
    if cmd in ("/pin", "/phone"):  # secrets: don't keep them in the chat
        await _delete(chat, msg["message_id"])
    h = commands.get(cmd) if cmd.startswith("/") else None
    if not h:
        h = commands.get("/help")
    try:
        await _send_reply(await h(arg.strip()) if h else None)
    except Exception as e:
        log.warning("command %s failed: %s", cmd, e)
        await notify(f"⚠️ Команда {cmd} не выполнилась: {e}")


async def _try_claim(chat: int | None, text: str) -> bool:
    global _owner_chat
    code = settings.bot_claim_code
    if not chat or not code or text.strip() != f"/start {code}":
        return False
    _owner_chat = chat
    if _db is not None:
        _db.set("owner_chat_id", str(chat))
    await notify("✅ <b>Чат привязан.</b> Сюда будут приходить коды, переводы и обновления.\n"
                 "Меню команд — кнопка слева от поля ввода, или /help.")
    log.info("owner chat claimed")
    return True


async def _on_callback(q: dict, callbacks: dict[str, Callback], commands: dict[str, Command]) -> None:
    chat = q.get("message", {}).get("chat", {}).get("id")
    try:
        await _call("answerCallbackQuery", {"callback_query_id": q["id"]})
    except Exception:
        pass
    if chat != _owner_chat:
        return
    prefix, _, arg = (q.get("data") or "").partition(":")
    mid = q["message"]["message_id"]
    try:
        if prefix == "cmd":  # menu buttons run a command
            h = commands.get(arg)
            await _send_reply(await h("") if h else None)
            return
        h = callbacks.get(prefix)
        if h:
            await _send_reply(await h(arg, mid))
    except Exception as e:
        log.warning("callback %s failed: %s", prefix, e)
        await notify(f"⚠️ Не получилось: {e}")
