"""The instance's own bot (Bot API): messages to the account owner and owner commands.

Only the chat NOTIFY_CHAT_ID is listened to; everyone else is ignored.
Commands:
  /pin 1234        - set the mini-app PIN (the message is deleted right away)
  /phone +65...    - phone for purchases with the foreign card
  /status          - state of Telegram and the mini-app
  /card            - re-read card requisites from the mini-app (shows only last 4 digits)
"""
from __future__ import annotations

import asyncio
import logging

import httpx

from .config import settings

log = logging.getLogger("altyn.bot")


def _client(timeout: float = 15) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, proxy=settings.tg_proxy or None)


def _api(method: str) -> str:
    return f"https://api.telegram.org/bot{settings.notify_bot_token}/{method}"


def enabled() -> bool:
    return bool(settings.notify_bot_token and settings.notify_chat_id)


async def notify(text: str) -> None:
    if not enabled():
        log.info("notify (bot off): %s", text)
        return
    try:
        async with _client() as c:
            await c.post(_api("sendMessage"), json={"chat_id": settings.notify_chat_id, "text": text})
    except Exception as e:
        log.warning("notify failed: %s", e)


async def command_loop(handlers) -> None:
    """Long-poll getUpdates and dispatch /commands from the owner's chat to handlers[cmd](arg)."""
    if not enabled():
        return
    offset = 0
    async with _client(timeout=70) as c:
        while True:
            try:
                r = await c.get(_api("getUpdates"), params={"timeout": 50, "offset": offset,
                                                            "allowed_updates": '["message"]'})
                for upd in r.json().get("result", []):
                    offset = upd["update_id"] + 1
                    msg = upd.get("message") or {}
                    if msg.get("chat", {}).get("id") != settings.notify_chat_id:
                        continue
                    text = (msg.get("text") or "").strip()
                    if not text.startswith("/"):
                        continue
                    cmd, _, arg = text.partition(" ")
                    cmd = cmd.split("@")[0].lower()
                    if cmd in ("/pin", "/phone"):  # secrets: don't keep them in the chat
                        await c.post(_api("deleteMessage"),
                                     json={"chat_id": settings.notify_chat_id, "message_id": msg["message_id"]})
                    h = handlers.get(cmd)
                    reply = await h(arg.strip()) if h else "Команды: /pin, /phone, /status, /card"
                    if reply:
                        await notify(reply)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("bot loop: %s", e)
                await asyncio.sleep(5)
