"""Telegram side: one user client, reads ONLY the dialog with the Altyn bot.

Nothing else of the account is read or exposed: other dialogs are touched only to
find the bot by its name when no username is configured.
"""
from __future__ import annotations

import asyncio
import logging
import time

from telethon import TelegramClient, events, types
from telethon.sessions import StringSession

from .config import settings
from .db import DB
from .netproxy import telethon_proxy
from .notify import notify
from .parse import parse_altyn_message
from .session import to_telethon

log = logging.getLogger("altyn.reader")


class Reader:
    def __init__(self, db: DB):
        self.db = db
        self.client: TelegramClient | None = None
        self.bot: types.InputPeerUser | None = None
        self.state = "starting"
        self.new_code = asyncio.Event()

    async def start(self) -> None:
        try:
            session = StringSession(to_telethon(settings.tg_session))
        except Exception:
            self.state = "bad_session"
            await notify("🔴 <b>TG_SESSION не читается.</b> Запусти настройку заново: "
                         "docker compose run --rm altyn-api setup")
            return
        self.client = TelegramClient(session, settings.tg_api_id, settings.tg_api_hash,
                                     proxy=telethon_proxy(settings.tg_proxy))
        await self.client.connect()
        if not await self.client.is_user_authorized():
            self.state = "logged_out"
            await notify("🔴 <b>Telegram-сессия разлогинена.</b> Войди заново: <code>docker compose run --rm altyn-api setup</code>")
            return
        self.bot = await self._resolve_bot()
        if self.bot is None:
            self.state = "bot_not_found"
            return
        self.client.add_event_handler(self._on_message, events.NewMessage(chats=[self.bot.user_id], incoming=True))
        self.client.add_event_handler(self._on_message, events.MessageEdited(chats=[self.bot.user_id], incoming=True))
        await self.catch_up()
        self.state = "connected"
        asyncio.create_task(self._poll_loop())

    async def _resolve_bot(self) -> types.InputPeerUser | None:
        if settings.altyn_bot_username:
            self.db.set("bot_username", settings.altyn_bot_username)
            return await self.client.get_input_entity(settings.altyn_bot_username)
        cached = self.db.get("bot_username")
        if cached:
            return await self.client.get_input_entity(cached)
        async for d in self.client.iter_dialogs():
            e = d.entity
            if isinstance(e, types.User) and e.bot:
                name = f"{e.username or ''} {e.first_name or ''}".lower()
                if "altyn" in name or "алтын" in name:
                    self.db.set("bot_username", e.username or str(e.id))
                    return await self.client.get_input_entity(e)
        return None

    async def catch_up(self) -> None:
        """Read everything after the cursor (on start and as a safety net to live updates)."""
        last = int(self.db.get("last_msg_id", "0") or 0)
        msgs = []
        async for m in self.client.iter_messages(self.bot, min_id=last, limit=None if last else 200):
            msgs.append(m)
        for m in reversed(msgs):
            await self._apply(m)

    async def _poll_loop(self) -> None:
        while True:
            await asyncio.sleep(settings.poll_seconds)
            try:
                if not self.client.is_connected():
                    await self.client.connect()
                await self.catch_up()
                self.state = "connected"
            except Exception as e:  # keep running; /health shows the state
                log.warning("catch-up failed: %s", e)
                self.state = "error"

    async def _on_message(self, event) -> None:
        await self._apply(event.message)

    async def _apply(self, m) -> None:
        text = m.message or ""
        at = int(m.date.timestamp())
        ev = parse_altyn_message(text)
        if ev is not None:
            if ev.kind == "code":
                self.db.add_code(m.id, at, ev.code)
                self.new_code.set()
            else:
                if ev.balance_kop is not None:
                    self.db.set("balance_kop", str(ev.balance_kop))
                    self.db.set("balance_at", str(at))
                if ev.kind in ("deposit", "debit"):
                    self.db.add_operation(
                        msg_id=m.id, at=at, kind=ev.kind, amount_kop=ev.amount_kop,
                        balance_after=ev.balance_kop, merchant=ev.merchant, last4=ev.last4,
                        orig_amount=ev.orig_amount, orig_currency=ev.orig_currency, raw_text=text,
                    )
        if m.id > int(self.db.get("last_msg_id", "0") or 0):
            self.db.set("last_msg_id", str(m.id))
        self.db.set("updated_at", str(int(time.time())))
