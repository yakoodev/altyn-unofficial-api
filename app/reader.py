"""Telegram side: one user client, reads ONLY the dialog with the Altyn bot.

Nothing else of the account is read or exposed: other dialogs are touched only to
find the bot by its name when no username is configured.
"""
from __future__ import annotations

import asyncio
import logging
import time

from telethon import TelegramClient, errors, events, types
from telethon.sessions import StringSession

from .config import settings
from .db import DB
from .netproxy import telethon_proxy
from .fmt import esc
from .notify import notify
from .parse import parse_altyn_message
from .session import to_telethon

log = logging.getLogger("altyn.reader")

AUTH_GONE = (errors.AuthKeyUnregisteredError, errors.SessionRevokedError, errors.UserDeactivatedError,
             errors.AuthKeyDuplicatedError, errors.SessionExpiredError)
OUTAGE_ALERT = 600  # seconds without a successful sync before the owner hears about it


class Reader:
    def __init__(self, db: DB):
        self.db = db
        self.client: TelegramClient | None = None
        self.bot: types.InputPeerUser | None = None
        self.state = "starting"
        self.last_error = ""
        self.last_ok = time.time()
        self.alerted = False
        self.started_at = int(time.time())
        self.format_alert_at = 0.0
        self.new_code = asyncio.Event()

    async def start(self) -> None:
        """Connect and keep the connection alive forever. Network/proxy trouble is retried
        with backoff; only a revoked or unreadable session stops it (the owner is told)."""
        try:
            session = StringSession(to_telethon(settings.tg_session))
        except Exception:
            self.state = "bad_session"
            await notify("🔴 <b>TG_SESSION не читается.</b> Запусти настройку заново: "
                         "<code>docker compose run --rm altyn-api setup</code>")
            return
        delay = 5
        while True:
            try:
                if self.client is None:
                    self.client = TelegramClient(session, settings.tg_api_id, settings.tg_api_hash,
                                                 proxy=telethon_proxy(settings.tg_proxy),
                                                 connection_retries=5, retry_delay=3, auto_reconnect=True)
                await self.client.connect()
                if not await self.client.is_user_authorized():
                    return await self._logged_out()
                self.bot = await self._resolve_bot()
                if self.bot is None:
                    self.state = "bot_not_found"
                    await notify("🔴 <b>Не нашёл диалог с ботом Altyn.</b> Укажи ALTYN_BOT_USERNAME в настройке.")
                    return
                break
            except AUTH_GONE:
                return await self._logged_out()
            except Exception as e:
                self.state = "connecting"
                self.last_error = f"{type(e).__name__}: {e}"
                log.warning("telegram connect failed (retry in %ss): %s", delay, self.last_error)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 120)
        self.client.add_event_handler(self._on_message, events.NewMessage(chats=[self.bot.user_id], incoming=True))
        self.client.add_event_handler(self._on_message, events.MessageEdited(chats=[self.bot.user_id], incoming=True))
        await self._sync()
        asyncio.create_task(self._poll_loop())

    async def _logged_out(self) -> None:
        self.state = "logged_out"
        await notify("🔴 <b>Telegram-сессия разлогинена или отозвана.</b> API отдаёт только сохранённые данные. "
                     "Войди заново: <code>docker compose run --rm altyn-api setup</code>")

    async def _sync(self) -> None:
        """One catch-up; tracks health and tells the owner about a long outage and the recovery."""
        try:
            if not self.client.is_connected():
                await self.client.connect()
            await self.catch_up()
        except AUTH_GONE:
            await self._logged_out()
            raise
        except Exception as e:
            self.state = "error"
            self.last_error = f"{type(e).__name__}: {e}"
            log.warning("catch-up failed: %s", self.last_error)
            down = time.time() - self.last_ok
            if down > OUTAGE_ALERT and not self.alerted:
                self.alerted = await notify(f"🟠 <b>Нет связи с Telegram уже {int(down // 60)} мин.</b> "
                                            f"Коды 3DS не придут, пока связь не вернётся.\n"
                                            f"<code>{esc(self.last_error[:200])}</code>") is not None
            return
        self.state = "connected"
        self.last_ok = time.time()
        self.last_error = ""
        if self.alerted:
            self.alerted = False
            await notify("🟢 <b>Связь с Telegram восстановлена.</b>")

    async def _poll_loop(self) -> None:
        while True:
            await asyncio.sleep(settings.poll_seconds)
            try:
                await self._sync()
            except AUTH_GONE:
                return
            except Exception:
                log.exception("sync crashed")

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
        """Read everything after the cursor (on start and as a safety net to live updates).

        Only this moves the cursor: a live update proves nothing about the messages before it,
        so each poll re-reads what came live. Storing a message twice is harmless."""
        last = int(self.db.get("last_msg_id", "0") or 0)
        msgs = []
        async for m in self.client.iter_messages(self.bot, min_id=last, limit=None if last else 200):
            msgs.append(m)
        for m in reversed(msgs):
            await self._apply(m)
            self.db.set("last_msg_id", str(m.id))

    async def _unknown_format(self, text: str, why: str = "сервис его не разобрал") -> None:
        """Tell the owner the bot wrote something new, at most once in 10 minutes."""
        log.warning("unparsed Altyn bot message (%s chars): %s", len(text), why)
        if time.time() - self.format_alert_at < 600:
            return
        self.format_alert_at = time.time()
        await notify(f"🟠 <b>Новый формат сообщения от бота Altyn</b>: {why}.\n"
                     f"Если это был код 3DS или операция, их могли не поймать. Перешли текст разработчику.\n"
                     f"<tg-spoiler>{esc(text[:600])}</tg-spoiler>")

    async def _on_message(self, event) -> None:
        await self._apply(event.message)

    async def _apply(self, m) -> None:
        text = m.message or ""
        at = int(m.date.timestamp())
        ev = parse_altyn_message(text)
        fresh = at >= self.started_at - 60  # not history read on the first start
        if ev is None and text.strip() and fresh:
            await self._unknown_format(text)
        if ev is not None:
            if ev.kind == "code":
                self.db.add_code(m.id, at, ev.code)
                self.new_code.set()
                if ev.extra.get("loose") and fresh:
                    await self._unknown_format(text, "код пойман запасным разбором, формулировка у Altyn поменялась")
            else:
                # an older message (late, edited or re-read) must not roll the balance back
                if ev.balance_kop is not None and m.id >= int(self.db.get("balance_msg_id", "0") or 0):
                    self.db.set("balance_msg_id", str(m.id))
                    self.db.set("balance_kop", str(ev.balance_kop))
                    self.db.set("balance_at", str(at))
                if ev.kind in ("deposit", "debit"):
                    self.db.add_operation(
                        msg_id=m.id, at=at, kind=ev.kind, amount_kop=ev.amount_kop,
                        balance_after=ev.balance_kop, merchant=ev.merchant, last4=ev.last4,
                        orig_amount=ev.orig_amount, orig_currency=ev.orig_currency, raw_text=text,
                    )
        self.db.set("updated_at", str(int(time.time())))
