"""HTTP API.

Compatible with the old altyn API: /health, /balance, /operations, /code (bot messages).
Mini-app data under /v2/... (see README).
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from decimal import Decimal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from pydantic import BaseModel

from .auth import require, require_key
from .config import settings
from .db import DB
from .miniapp import MiniApp, MiniAppError, PinProblem
from .fmt import err_text, esc, now, rub, when
from .notify import attach_db, bot_loop, notify
from .notify import edit as edit_msg
from .reader import Reader
from .secretbox import seal, unseal
from .transfers import Transfers, public as transfer_public
from .updater import Updater, current_version

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # its request lines contain the bot token

db = DB(settings.db_path)
attach_db(db)
reader = Reader(db)
miniapp = MiniApp(db, reader)
transfers = Transfers(db, miniapp, notify, edit_msg)
updater = Updater(db, notify, edit_msg)


# --- owner bot commands ----------------------------------------------------
STATE = {"connected": "🟢 подключён", "ok": "🟢 вход выполнен", "idle": "⚪ ещё не входил",
         "need_pin": "🔴 нужен ПИН (/pin)", "error": "🟠 ошибка входа", "logged_out": "🔴 сессия разлогинена",
         "bad_session": "🔴 сессия не читается", "bot_not_found": "🟠 бот Altyn не найден", "starting": "⚪ запуск"}
MENU = [[("💰 Баланс", "cmd:/balance"), ("📜 Операции", "cmd:/ops"), ("💳 Карта", "cmd:/card")],
        [("➕ Пополнить", "cmd:/topup"), ("💸 Переводы", "cmd:/transfers")],
        [("🔄 Обновления", "cmd:/update"), ("ℹ️ Статус", "cmd:/status")]]
NET_NAMES = {"trc20": "TRC20 (Tron)", "ton": "TON", "bsc": "BNB Chain (BEP20)", "polygon": "Polygon",
             "arbitrum": "Arbitrum", "erc20": "Ethereum (ERC20)"}
TOPUP = [[("USDT · TRC20", "top:usdt:trc20"), ("USDT · TON", "top:usdt:ton"), ("USDT · BNB Chain", "top:usdt:bsc")],
         [("USDT · Polygon", "top:usdt:polygon"), ("USDT · Arbitrum", "top:usdt:arbitrum"), ("USDT · Ethereum", "top:usdt:erc20")],
         [("USDC · Polygon", "top:usdc:polygon"), ("USDC · BNB Chain", "top:usdc:bsc"), ("USDC · Arbitrum", "top:usdc:arbitrum")]]


async def cmd_help(_arg: str):
    return ("🤖 <b>Бот Altyn API</b>\n\n"
            "Сюда приходят: выданные коды 3DS и реквизиты, запросы переводов (с кнопкой подтверждения), "
            "новые версии сервиса, проблемы с сессией и ПИНом.\n\n"
            "/status — состояние · /balance — баланс · /ops — операции\n"
            "/topup — адреса пополнения · /transfers — переводы · /card — реквизиты карты\n"
            "<code>/pin 1234</code> — ПИН мини-аппа · <code>/phone +65…</code> — телефон для покупок\n"
            "/update — проверить обновления", MENU)


async def cmd_pin(arg: str):
    try:
        miniapp.set_pin(arg)
    except ValueError:
        return "⚠️ ПИН — 4–8 цифр: <code>/pin 1234</code>"
    miniapp.token = None
    try:
        await miniapp.login()
        return "✅ <b>ПИН сохранён</b>, вход в мини-апп работает. Сообщение с ПИНом я удалил."
    except PinProblem:
        return None  # login() already told the owner what is wrong
    except Exception as e:
        return f"⚠️ ПИН сохранён, но вход не удался: {err_text(e)}"


async def cmd_phone(arg: str):
    phone = re.sub(r"[^\d+]", "", arg)
    if not re.fullmatch(r"\+\d{7,15}", phone):
        return "⚠️ Телефон с кодом страны: <code>/phone +6512345678</code>"
    db.set("purchase_phone", seal(phone))
    return f"✅ <b>Телефон для покупок сохранён</b> (…{phone[-4:]}). Сообщение с ним я удалил."


async def cmd_status(_arg: str):
    phone = db.get("purchase_phone")
    cards = [k.split(":", 1)[1] for k in db.keys("card:")]
    lines = [
        f"ℹ️ <b>Altyn API {esc(current_version())}</b>",
        f"Telegram: {STATE.get(reader.state, esc(reader.state))}",
        f"Мини-апп: {STATE.get(miniapp.state, esc(miniapp.state))}",
        f"Бот Altyn: @{esc(db.get('bot_username') or '—')}",
        f"ПИН: {'задан' if db.get('pin') else '❗ не задан (/pin)'}",
        f"Реквизиты карт: {', '.join('··' + c for c in cards) if cards else 'не сохранены (/card)'}",
        f"Телефон для покупок: {'…' + unseal(phone)[-4:] if phone else 'не задан (/phone)'}",
    ]
    return "\n".join(lines), MENU


async def cmd_balance(_arg: str):
    try:
        accs = await miniapp.accounts()
        lines = [f"💰 <b>{rub(a['balance'])}</b>" + (f" · {esc(a['currency'])}" if a["currency"] != "RUB" else "")
                 for a in accs]
        src = "мини-апп"
    except Exception as e:
        bal = db.get("balance_kop")
        if not bal:
            return f"⚠️ Баланс недоступен: {err_text(e)}"
        lines, src = [f"💰 <b>{rub(int(bal) / 100)}</b>"], f"сообщения бота Altyn (мини-апп: {err_text(e)})"
    return "\n".join(lines) + f"\n<i>{src}, {now()}</i>", [[("📜 Операции", "cmd:/ops")]]


def _op_line(o: dict) -> str:
    amt = Decimal(str(o.get("amount") or 0))
    out = o.get("type") in ("withdraw", "transfer_out", "payment", "purchase")
    sign = "−" if out else "+"
    icon = {"deposit": "⬇️", "transfer_in": "⬇️", "transfer_out": "💸", "withdraw": "💳"}.get(o.get("type"), "•")
    orig = ""
    if o.get("original_currency") and o.get("original_currency") != o.get("currency"):
        orig = f" ({esc(o.get('original_amount'))} {esc(o['original_currency'])})"
    status = "" if o.get("status") in (2, "2", None) else " ⏳"
    return f"{icon} <b>{sign}{rub(amt)}</b>{orig} · {esc(o.get('label') or '')} · {when(o.get('created_at'))}{status}"


async def cmd_ops(_arg: str):
    try:
        page = await miniapp.transactions(None)
        ops = page.get("results", [])[:8]
        return "📜 <b>Последние операции</b>\n" + "\n".join(_op_line(o) for o in ops)
    except Exception as e:
        ops = db.operations(8, None)
        if not ops:
            return f"⚠️ Операции недоступны: {err_text(e)}"
        lines = [f"{'⬇️' if o['kind'] == 'deposit' else '💳'} <b>{'+' if o['kind'] == 'deposit' else '−'}"
                 f"{rub(o['amount_kop'] / 100)}</b> · {esc(o['merchant'] or '')} · {when(o['at'])}" for o in ops]
        return "📜 <b>Последние операции</b> (из сообщений бота Altyn)\n" + "\n".join(lines)


async def cmd_topup(_arg: str):
    return "➕ <b>Пополнение криптой</b>\nВыбери монету и сеть: покажу адрес и курс.", TOPUP


async def cb_topup(arg: str, mid: int):
    coin, _, net = arg.partition(":")
    title = f"{esc(coin.upper())} · {esc(NET_NAMES.get(net, net.upper()))}"
    await edit_msg(mid, f"➕ <b>{title}</b>\n⏳ Получаю адрес…", TOPUP)
    try:
        d = await miniapp.deposit_crypto(coin, net)
        rate = re.sub(r"[^\d.,]", "", str(d["rate_rub"])).replace(",", ".")
        text = (f"➕ <b>{title}</b>\n"
                f"Адрес: <code>{esc(d['address'])}</code>\n"
                f"Курс: <b>{rub(rate) if rate else esc(d['rate_rub'])}</b> за 1 {esc(coin.upper())} · {now()}\n"
                f"<i>Отправляй только {esc(coin.upper())} и только в сети {esc(NET_NAMES.get(net, net))}, "
                f"иначе деньги потеряются. Зачисление в рублях по курсу на момент поступления.</i>")
    except Exception as e:
        text = f"➕ <b>{title}</b>\n⚠️ Не получилось: {err_text(e)}"
    await edit_msg(mid, text, TOPUP)


async def cmd_transfers(_arg: str):
    ts = db.transfers(8)
    if not ts:
        return "💸 Переводов через API ещё не было."
    icon = {"pending": "⏳", "confirmed": "🔄", "submitted": "✅", "rejected": "❌", "expired": "⌛",
            "failed": "⚠️", "needs_step": "❓"}
    lines = []
    for t in ts:
        name = json.loads(db.get(f"trprev:{t['id']}") or "{}").get("recipient_name") or t["phone"]
        lines.append(f"{icon.get(t['status'], '•')} #{t['id']} · <b>{rub(t['amount'])}</b> → {esc(name)} · "
                     f"{when(t['created_at'])}")
    return "💸 <b>Последние переводы</b>\n" + "\n".join(lines)


async def cmd_update(_arg: str):
    return await updater.check(manual=True)


CARD_TTL = 300  # seconds the requisites message stays in the chat


def _secret(v) -> str:
    """Hidden until tapped, copied by tapping again."""
    return f"<tg-spoiler><code>{esc(v)}</code></tg-spoiler>" if v else "—"


async def _card_text(refresh: bool) -> str:
    last4 = None
    stored = db.keys("card:")
    if stored and not refresh:
        last4 = stored[0].split(":", 1)[1]
        c = {"last4": last4, **unseal(db.get(f"card:{last4}"))}
    else:
        c = await miniapp.refresh_card_secret()
    a = c.get("address") or {}
    phone = db.get("purchase_phone")
    try:
        acc = (await miniapp.accounts())[0].get("account_number")
    except Exception:
        acc = None
    pan = " ".join(c["pan"][i:i + 4] for i in range(0, len(c["pan"]), 4))
    return "\n".join([
        f"💳 <b>Карта ··{esc(c['last4'])}</b>" + (" · перечитана из мини-аппа" if refresh or not stored else ""),
        f"Номер: {_secret(pan)}",
        f"Срок: {_secret(c.get('expiry'))} · CVV: {_secret(c.get('cvv'))}",
        f"Держатель: {_secret(c.get('holder'))}",
        "",
        "<b>Billing-адрес</b>",
        f"Улица: {_secret(a.get('addressLine'))}",
        f"Город: {_secret(a.get('city'))} · индекс: {_secret(a.get('postalCode'))}",
        f"Страна: {_secret(a.get('country'))}",
        "",
        f"Телефон для покупок: {_secret(unseal(phone)) if phone else 'не задан (/phone)'}",
        f"Счёт Алтына: {_secret(acc)}",
        "",
        f"<i>Сообщение сотрётся через {CARD_TTL // 60} мин · {now()}</i>",
    ])


CARD_BUTTONS = [[("🗑 Убрать сейчас", "card:hide"), ("🔄 Перечитать из мини-аппа", "card:refresh")]]


async def _card_send(refresh: bool, mid: int | None = None):
    try:
        text = await _card_text(refresh)
    except Exception as e:
        return f"⚠️ Реквизиты не прочитались: {err_text(e)}"
    if mid:
        await edit_msg(mid, text, CARD_BUTTONS)
    else:
        mid = await notify(text, CARD_BUTTONS)
    if mid:
        asyncio.get_running_loop().call_later(CARD_TTL, lambda: asyncio.ensure_future(_card_hide(mid)))
    return None


async def _card_hide(mid: int) -> None:
    await edit_msg(mid, f"💳 <i>Реквизиты скрыты · {now()}.</i> /card — показать снова.")


async def cmd_card(_arg: str):
    return await _card_send(refresh=False)


async def cb_card(arg: str, mid: int):
    if arg == "hide":
        await _card_hide(mid)
        return None
    return await _card_send(refresh=True, mid=mid)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    tasks = [
        asyncio.create_task(reader.start()),
        asyncio.create_task(bot_loop(
            commands={"/start": cmd_help, "/help": cmd_help, "/status": cmd_status, "/balance": cmd_balance,
                      "/ops": cmd_ops, "/topup": cmd_topup, "/transfers": cmd_transfers, "/pin": cmd_pin,
                      "/phone": cmd_phone, "/card": cmd_card, "/update": cmd_update},
            callbacks={"upd": updater.approve, "skip": updater.skip, "top": cb_topup, "card": cb_card,
                       "trok": transfers.confirm, "trno": transfers.reject},
            on_claim=updater.check)),
        asyncio.create_task(updater.loop()),
        asyncio.create_task(transfers.expire_loop()),
    ]
    yield
    for t in tasks:
        t.cancel()
    if reader.client:
        await reader.client.disconnect()


app = FastAPI(title="Altyn unofficial API", lifespan=lifespan)


def _rub(kop: int | None) -> float | None:
    return None if kop is None else kop / 100


def _op_out(o: dict) -> dict:
    return {
        "id": o["msg_id"],
        "at": o["at"],
        "kind": o["kind"],
        "amount": _rub(o["amount_kop"]),
        "currency": "RUB",
        "orig_amount": o["orig_amount"],
        "orig_currency": o["orig_currency"],
        "counterparty": o["merchant"],
        "card_last4": o["last4"],
        "balance_after": _rub(o["balance_after"]),
        "text": o["raw_text"],
    }


def _mini(fn):
    """Map mini-app failures to HTTP errors (functools.wraps keeps the signature for FastAPI)."""
    @functools.wraps(fn)
    async def wrapper(*a, **kw):
        try:
            return await fn(*a, **kw)
        except PinProblem as e:
            raise HTTPException(503, f"mini-app locked: {e.detail}")
        except MiniAppError as e:
            # the mini-app's own "not found / not available" answers are client errors, not outages
            code = 404 if e.status in (400, 404) else 502
            raise HTTPException(code, {"miniapp_status": e.status, "detail": e.detail})
        except httpx.HTTPError as e:  # only the type: the message may contain a private link
            logging.getLogger("altyn.api").warning("mini-app unreachable: %s", type(e).__name__)
            raise HTTPException(503, f"mini-app unreachable: {type(e).__name__}")
    return wrapper


# --- v1: compatible with the old API (bot messages) -----------------------
@app.get("/health")
async def health():
    synced = int(db.get("updated_at", "0") or 0)
    out = {"ok": reader.state == "connected", "telegram": reader.state,
           "miniapp": miniapp.state, "bot": db.get("bot_username"), "version": current_version(),
           "last_sync_ago": int(time.time() - reader.last_ok)}
    if reader.last_error:
        out["telegram_error"] = reader.last_error[:200]
    if synced:
        out["last_bot_message_ago"] = int(time.time()) - synced
    return out


WEB = Path(__file__).parent / "web"
WEB_HEADERS = {"Content-Security-Policy": "default-src 'self'; img-src 'self' data: blob:; frame-ancestors 'none'; "
                                          "base-uri 'none'; form-action 'self'",
               "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-cache"}


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse("/ui")


@app.get("/ui", include_in_schema=False)
async def web_ui():
    return FileResponse(WEB / "index.html", headers=WEB_HEADERS)


@app.get("/ui/{name}", include_in_schema=False)
async def web_asset(name: str):
    if name not in ("app.js", "app.css"):
        raise HTTPException(404)
    return FileResponse(WEB / name, headers=WEB_HEADERS)


@app.get("/v2/me")
async def me(scopes: set = Depends(require_key)):
    """What this key may do (used by the web UI)."""
    return {"scopes": sorted(scopes), "version": current_version()}


@app.get("/balance", dependencies=[Depends(require_key)])
async def balance():
    bal = db.get("balance_kop")
    last = db.operations(1, None)
    return {
        "balance": _rub(int(bal)) if bal else None,
        "currency": "RUB",
        "last_operation": _op_out(last[0]) if last else None,
        "updated_at": int(db.get("updated_at", "0") or 0) or None,
    }


@app.get("/operations", dependencies=[Depends(require_key)])
async def operations(limit: int = Query(50, ge=1, le=500), since: int | None = None):
    return {"operations": [_op_out(o) for o in db.operations(limit, since)]}


_background: set[asyncio.Task] = set()  # asyncio itself keeps only weak references


def _later(coro) -> None:
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)


CODE_REPEAT = 120  # seconds during which the same `request` gets its code again


@app.get("/code", dependencies=[Depends(require_key)])
async def code(request: Request, since: int = 0, wait: int = Query(0, ge=0, le=120),
               request_id: str | None = Query(None, alias="request", min_length=8, max_length=100)):
    """3DS code: lives code_ttl_seconds and is handed out once; the owner is told about each issue.

    `request` (optional, a random string, new for every code you wait for) makes a retry safe: if the
    answer was lost on the way, the same key with the same `request` gets the same code for 2 more minutes.
    """
    to = request_id and hashlib.sha256(f"{request.headers['authorization']}\n{request_id}".encode()).hexdigest()
    deadline = time.monotonic() + wait
    while True:
        if await request.is_disconnected():  # nobody to answer: keep the code for the retry
            return {"code": None}
        if to and (got := db.repeat_code(since, CODE_REPEAT, to)):
            return {"code": got["code"], "at": got["at"]}
        got = db.take_code(since, settings.code_ttl_seconds, to)
        if got:
            # in the background: a slow Bot API must not delay the code
            _later(notify(f"🔐 <b>Выдан код 3DS</b> по API · пришёл в {when(got['at'], '%H:%M:%S')}"))
            return {"code": got["code"], "at": got["at"]}
        left = deadline - time.monotonic()
        if left <= 0:
            return {"code": None}
        reader.new_code.clear()
        try:
            await asyncio.wait_for(reader.new_code.wait(), timeout=left)
        except asyncio.TimeoutError:
            pass


# --- v2: mini-app ------------------------------------------------------------
@app.get("/v2/balance", dependencies=[Depends(require_key)])
@_mini
async def v2_balance():
    """Re-read from Altyn about 3 minutes after its bot writes something, otherwise as of `fetched_at`."""
    snap = await miniapp.snapshot()
    return {"accounts": [{"currency": a["currency"], "balance": float(a["balance"])} for a in snap["accounts"]],
            "fetched_at": snap["at"]}


@app.get("/v2/operations", dependencies=[Depends(require_key)])
@_mini
async def v2_operations(cursor: str | None = None, type: str | None = None, method_key: str | None = None):
    """Mini-app history, 20 per page; pass `next_cursor` back as `cursor`.

    The first page without filters is re-read from Altyn about 3 minutes after its bot writes something,
    otherwise it is as of `fetched_at`. Other pages and filters go to Altyn every time: do not poll them.
    """
    if cursor or type or method_key:
        page, at = await miniapp.transactions(cursor, type=type, method_key=method_key), int(time.time())
    else:
        snap = await miniapp.snapshot()
        page, at = snap["page"], snap["at"]
    nxt = page.get("next")
    nxt_cursor = re.search(r"cursor=([^&]+)", nxt).group(1) if nxt and "cursor=" in nxt else None
    return {"operations": page.get("results", []), "next_cursor": nxt_cursor, "fetched_at": at}


@app.get("/v2/operations/{token}", dependencies=[Depends(require_key)])
@_mini
async def v2_operation(token: str):
    return await miniapp.transaction(token)


@app.get("/v2/operations/{token}/receipt", dependencies=[Depends(require_key)])
@_mini
async def v2_receipt(token: str):
    r = await miniapp.receipt(token)
    return Response(r.content, media_type=r.headers.get("content-type", "application/pdf"))


@app.get("/v2/limits/{kind}", dependencies=[Depends(require_key)])
@_mini
async def v2_limits(kind: str):
    if kind not in ("deposit", "withdraw", "payment"):
        raise HTTPException(400, "kind: deposit | withdraw | payment")
    return await miniapp.limits(kind)


@app.get("/v2/topup/methods", dependencies=[Depends(require_key)])
@_mini
async def v2_topup_methods():
    return [{"id": m["id"], "name": m["name"], "code_name": m["code_name"]} for m in await miniapp.methods("deposit")]


@app.get("/v2/topup/{coin}", dependencies=[Depends(require_key)])
@_mini
async def v2_topup_crypto(coin: str, network: str | None = None):
    """Deposit address and RUB rate. Without `network` returns all networks."""
    if network:
        try:
            return await miniapp.deposit_crypto(coin, network)
        except ValueError as e:
            raise HTTPException(400, str(e))
    try:
        first = await miniapp.deposit_crypto(coin)
    except ValueError as e:
        raise HTTPException(400, str(e))
    out = [first]
    for net in first["networks"]:  # the form itself lists the coin's networks
        if net == first["network"]:
            continue
        try:
            out.append(await miniapp.deposit_crypto(coin, net))
        except (MiniAppError, ValueError):
            pass  # network not reachable this way
    return {"coin": coin.upper(), "rate_rub": first["rate_rub"],
            "networks": [{"network": x["network"], "address": x["address"]} for x in out]}


@app.get("/v2/cards", dependencies=[Depends(require_key)])
@_mini
async def v2_cards():
    keep = ("id", "last_4_digits", "holder_name", "effective_status", "card_type", "payment_system",
            "display_rate", "display_commission_percent", "display_processing_limits",
            "apple_pay_available", "google_pay_available")
    return [{k: c.get(k) for k in keep} for c in await miniapp.cards()]


class TransferIn(BaseModel):
    phone: str
    amount: float


@app.post("/v2/transfers", dependencies=[Depends(require("transfer"))])
async def v2_transfer_create(body: TransferIn):
    """Ask for a transfer to another Altyn wallet. Money moves only after the account
    owner presses Confirm in the instance bot; poll GET /v2/transfers/{id} for the result."""
    try:
        return await transfers.request(body.phone, body.amount)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/v2/transfers/{tid}", dependencies=[Depends(require("transfer"))])
async def v2_transfer_get(tid: int):
    t = db.transfer(tid)
    if not t:
        raise HTTPException(404, "no such transfer")
    return transfer_public(t)


@app.get("/v2/card/{last4}/secret", dependencies=[Depends(require("card"))])
@_mini
async def v2_card_secret(last4: str, refresh: bool = False):
    """Card requisites in storeforge's CardSecret format. Scope "card" only."""
    stored = db.get(f"card:{last4}")
    sec = (await miniapp.refresh_card_secret(last4)) if refresh or not stored else unseal(stored)
    phone = db.get("purchase_phone")
    await notify(f"💳 <b>Выданы реквизиты карты ··{esc(last4)}</b> по API · {now()}")
    return {
        "pan": sec["pan"], "expiry": sec["expiry"], "cvv": sec["cvv"], "holder": sec["holder"],
        "address": sec["address"], "phone": unseal(phone) if phone else None,
    }
