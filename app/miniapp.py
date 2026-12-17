"""Client of the Altyn mini-app backend (api.lk.altyn.one). See docs/miniapp-api.md.

Login: initData from Telegram (RequestMainWebView) -> /auth/from-telegram/ -> session,
then /auth/verify-pin/ with the stored PIN. A rejected PIN is retried
only after long pauses (PIN_RETRY); then the owner is asked for a new one via the instance bot.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from telethon import functions

from .cardpage import parse_card_page
from .config import settings
from .db import DB
from .notify import notify
from .secretbox import seal, unseal

log = logging.getLogger("altyn.miniapp")

HDR = {"X-Brand-Slug": "altyn", "Accept": "application/json",
       "Origin": "https://lk.altyn.one", "Referer": "https://lk.altyn.one/"}
CRYPTO_NETS = {"trc20": "", "ton": "ton", "bsc": "bsc", "bep20": "bsc", "polygon": "polygon",
               "ethereum": "ethereum", "erc20": "ethereum", "arbitrum": "arbitrum"}


# Altyn sometimes refuses a correct PIN for a while (2026-12-17: about half an hour, in its own app too),
# so a refused PIN is tried again after these pauses before the owner is asked for a new one.
PIN_RETRY = (5 * 60, 30 * 60, 60 * 60)

# Altyn locks the mini-app after about 5 idle minutes, so every visit costs a PIN entry. API clients may
# poll as often as they like: the balance and the history are re-read only when something has happened.
SETTLE = 3 * 60  # after the last message of the Altyn bot: one visit covers the 3DS code and the debit
MAX_AGE = 12 * 3600  # a visit without any event, in case a bot message never came
FAIL_PAUSE = 10 * 60  # no new visit after a failed one


class MiniAppError(Exception):
    def __init__(self, status: int, detail: Any):
        super().__init__(f"{status}: {detail}")
        self.status, self.detail = status, detail


class PinProblem(MiniAppError):
    pass


class MiniApp:
    def __init__(self, db: DB, reader):
        self.db = db
        self.reader = reader  # gives the Telethon client and the bot peer
        self.http = httpx.AsyncClient(base_url=settings.miniapp_api, headers=HDR, timeout=30)
        self.token: str | None = None
        self.state = "idle"  # idle | ok | need_pin | error
        self._retry_at = 0.0  # no login before this time
        self._pin_refusals = 0  # in a row
        self._snap: dict | None = None  # balance + first history page, see snapshot()
        self._snap_retry_at = 0.0
        self._snap_error: Exception | None = None
        self._snap_lock = asyncio.Lock()
        self._last_ok = time.time()  # last answered request: shows how fast the PIN unlock expires
        self._lock = asyncio.Lock()

    # --- PIN and secrets -------------------------------------------------
    def get_pin(self) -> str | None:
        s = self.db.get("pin")
        return unseal(s) if s else None

    def set_pin(self, pin: str) -> None:
        if not re.fullmatch(r"\d{4,8}", pin):
            raise ValueError("PIN must be 4-8 digits")
        self.db.set("pin", seal(pin))
        self._pin_refusals, self._retry_at, self._snap_retry_at = 0, 0.0, 0.0
        if self.state == "need_pin":
            self.state = "idle"

    # --- login -----------------------------------------------------------
    async def _init_data(self) -> str:
        c = self.reader.client
        bot = self.reader.bot
        res = await c(functions.messages.RequestMainWebViewRequest(peer=bot, bot=bot, platform="android"))
        frag = urlparse(res.url).fragment
        # parse_qs decodes the fragment once, which yields the canonical initData string.
        raw = parse_qs(frag).get("tgWebAppData", [None])[0]
        if not raw:
            raise MiniAppError(0, "no tgWebAppData in webview url")
        return raw

    async def login(self) -> None:
        if self.state == "need_pin":
            raise PinProblem(0, "ПИН не подошёл, жду новый: /pin 1234")
        pin = self.get_pin()
        if not pin:
            self.state = "need_pin"
            await notify("🔑 <b>ПИН мини-аппа не задан.</b> Пришли его: <code>/pin 1234</code>")
            raise PinProblem(0, "ПИН мини-аппа не задан: /pin 1234")
        # after a failed login wait a bit instead of asking Telegram for a webview on every request
        if (pause := self._retry_at - time.time()) > 0:
            raise MiniAppError(503, f"вход в мини-апп не удался, повтор через {int(pause // 60) + 1} мин")

        r = await self.http.post("/auth/from-telegram/", json={"init_data": await self._init_data()})
        body = r.json()
        if r.status_code != 200 or not body.get("session"):
            self.state = "error"
            self._retry_at = time.time() + 60
            raise MiniAppError(r.status_code, body)
        await self.verify_pin(body["session"])
        log.info("mini-app login ok")

    async def verify_pin(self, token: str) -> None:
        """Unlock a session with the PIN. The unlock expires after some idle minutes while the
        session itself stays open, so this is repeated on `need_verify_pin`."""
        pin = self.get_pin()
        if not pin:
            self.state = "need_pin"
            raise PinProblem(0, "ПИН мини-аппа не задан: /pin 1234")
        auth = {"Authorization": f"Bearer {token}"}
        st = (await self.http.get("/auth/pin-status/", headers=auth)).json()
        if st.get("pin_enabled") and not st.get("pin_verified"):
            if int(st.get("pin_remaining_attempts", 0) or 0) <= 1:
                self.state = "need_pin"
                await notify("🔴 <b>У ПИНа мини-аппа осталась 1 попытка или меньше.</b> "
                             "Автоматический ввод остановлен, проверь ПИН вручную.")
                raise PinProblem(0, "у ПИНа осталась 1 попытка, автоввод остановлен")
            log.info("entering the PIN, %d s after the last answered request", time.time() - self._last_ok)
            v = await self.http.post("/auth/verify-pin/", json={"pin_code": pin}, headers=auth)
            if v.status_code >= 500:
                self.state = "error"
                raise MiniAppError(v.status_code, "verify-pin server error")
            if v.status_code != 200:
                left = (await self.http.get("/auth/pin-status/", headers=auth)).json().get("pin_remaining_attempts")
                log.warning("verify-pin refused: HTTP %s %s, attempts %s -> %s", v.status_code,
                            v.text[:300].replace(pin, "***"), st.get("pin_remaining_attempts"), left)
                self.token = None
                self._pin_refusals += 1
                # always leave the owner at least two attempts
                if left is not None and int(left) > 2 and self._pin_refusals <= len(PIN_RETRY):
                    pause = PIN_RETRY[self._pin_refusals - 1]
                    self.state = "error"
                    self._retry_at = time.time() + pause
                    if self._pin_refusals == 1:
                        await notify("🟠 <b>Алтын не принял ПИН мини-аппа.</b> Бывает, что это временный сбой у них, "
                                     f"попробую ещё раз через {pause // 60} мин. Если ты менял ПИН, пришли новый: "
                                     "<code>/pin 1234</code>")
                    raise MiniAppError(503, f"Алтын не принял ПИН, повтор через {pause // 60} мин")
                self.state = "need_pin"
                self.db.delete("pin")
                await notify("🔴 <b>ПИН мини-аппа не подошёл</b> (возможно, его сменили). "
                             "Пришли новый командой /pin 1234. До этого мини-апп не используется.")
                raise PinProblem(v.status_code, v.json())
            if v.json().get("need_change_pin"):
                await notify("🔑 <b>Мини-апп просит сменить ПИН.</b> Смени его в приложении и пришли новый: <code>/pin 1234</code>")
        self._pin_refusals = 0
        self.token = token
        self.state = "ok"

    # --- requests --------------------------------------------------------
    async def _send(self, method: str, path: str, **kw) -> httpx.Response:
        """One request; a dropped connection is retried once, but only for GET: a POST may move money."""
        headers = {"Authorization": f"Bearer {self.token}"}
        try:
            return await self.http.request(method, path, headers=headers, **kw)
        except httpx.TimeoutException:
            raise  # already waited long enough
        except httpx.TransportError as e:
            if method != "GET":
                raise
            log.warning("mini-app connection failed (%s), retrying", type(e).__name__)
            await asyncio.sleep(1)
            return await self.http.request(method, path, headers=headers, **kw)

    async def _req(self, method: str, path: str, *, raw: bool = False, **kw):
        async with self._lock:
            if not self.token:
                await self.login()
        for attempt in (1, 2):
            r = await self._send(method, path, **kw)
            if r.status_code in (401, 403) and attempt == 1:
                try:
                    body = r.json()
                except Exception:
                    body = {}
                closed = body.get("session_is_closed") or r.status_code == 401
                if closed or body.get("need_verify_pin"):
                    async with self._lock:
                        if closed:
                            self.token = None
                            await self.login()
                        else:
                            await self.verify_pin(self.token)
                    continue
            if r.status_code >= 400:
                try:
                    detail = r.json()
                except Exception:
                    detail = r.text[:300]
                raise MiniAppError(r.status_code, detail)
            self._last_ok = time.time()
            return r if raw else r.json()

    # --- data ------------------------------------------------------------
    async def accounts(self) -> list[dict]:
        return (await self._req("GET", "/account/")).get("results", [])

    async def transactions(self, cursor: str | None = None, **filters) -> dict:
        params = {k: v for k, v in filters.items() if v is not None}
        if cursor:
            params["cursor"] = cursor
        return await self._req("GET", "/transaction/", params=params)

    async def snapshot(self) -> dict:
        """{accounts, page, at}: one visit per event instead of one per API request."""
        async with self._snap_lock:
            now = time.time()
            event = int(self.db.get("updated_at", "0") or 0) + SETTLE  # last bot message
            at = self._snap["at"] if self._snap else 0
            if self._snap and not (at < event <= now or now - at > MAX_AGE):
                return self._snap
            if now < self._snap_retry_at:
                raise self._snap_error
            try:
                self._snap = {"accounts": await self.accounts(), "page": await self.transactions(), "at": int(now)}
            except PinProblem:
                raise  # Altyn was not asked; works again as soon as the owner sends the PIN
            except (MiniAppError, httpx.HTTPError) as e:
                self._snap_retry_at, self._snap_error = time.time() + FAIL_PAUSE, e
                raise
            return self._snap

    async def transaction(self, token: str) -> dict:
        return await self._req("GET", f"/transaction/{token}/")

    async def receipt(self, token: str) -> httpx.Response:
        return await self._req("GET", f"/lk/transaction/{token}/receipt/", raw=True)

    async def limits(self, kind: str) -> list:
        return await self._req("GET", "/conditions/limits/", params={"type": kind})

    async def methods(self, kind: str) -> list:
        return await self._req("GET", "/processing/", params={"type": kind})

    async def cards(self) -> list[dict]:
        return await self._req("GET", "/cards/")

    async def profile(self) -> dict:
        return await self._req("GET", "/profile/me/")

    async def deposit_crypto(self, coin: str, network: str | None = None) -> dict:
        """Deposit form of a coin/network: address and RUB rate (opening it moves no money).
        network=None -> the coin's default network (USDT: TRC20, USDC: Polygon)."""
        coin = coin.lower()
        if coin not in ("usdt", "usdc"):
            raise ValueError("coin: usdt | usdc")
        if network is None:
            seg = "" if coin == "usdt" else "usdc-polygon/"
        else:
            net = CRYPTO_NETS.get(network.lower())
            if net is None:
                raise ValueError("unknown network")
            if coin == "usdt":
                seg = f"{net}/" if net else ""
            else:
                seg = f"usdc-{net or 'trc20'}/"
        form = await self._req("POST", f"/crypto-processing/api/altspot/{seg}deposit/start/", json={})
        p = form["data"]["json_schema"]["properties"]
        rate = re.sub(r"[^\d.,]", "", str(p.get("rate", {}).get("default", ""))).replace(",", ".")
        return {
            "coin": coin.upper(),
            "network": p["blockchain_network"]["default"],
            "networks": p["blockchain_network"].get("enum", []),
            "address": p["address"]["default"],
            "rate_rub": float(rate) if rate else None,
        }

    async def card_requisites(self, card_id: int) -> dict:
        """PAN/expiry/CVV/holder/billing address from the provider page (needs the PIN)."""
        pin = self.get_pin()
        if not pin:
            raise PinProblem(0, "ПИН мини-аппа не задан: /pin 1234")
        r = await self._req("POST", "/lk/cards/verify-pin/", json={"card_id": int(card_id), "pin_code": pin})
        url = r.get("iframe_url")
        if not url:
            raise MiniAppError(0, "no iframe_url")
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as c:
            page = await c.get(url, headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14) Telegram"})
        page.raise_for_status()
        return parse_card_page(page.text)

    async def refresh_card_secret(self, last4: str | None = None) -> dict:
        cards = await self.cards()
        card = next((c for c in cards if c.get("effective_status") == "active"
                     and (last4 is None or c.get("last_4_digits") == last4)), None)
        if not card:
            raise MiniAppError(404, "active card not found")
        sec = await self.card_requisites(card["id"])
        old = self.db.get(f"card:{card['last_4_digits']}")
        if old and unseal(old).get("pan") != sec["pan"]:
            await notify(f"💳 <b>Реквизиты карты ··{card['last_4_digits']} изменились</b> (перевыпуск?). Новые уже сохранены.")
        self.db.set(f"card:{card['last_4_digits']}", seal(sec))
        return {"card_id": card["id"], "last4": card["last_4_digits"], **sec}
