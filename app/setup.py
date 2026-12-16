"""Interactive setup wizard: `docker compose run --rm altyn-api setup`.

Walks the host through everything and writes /data/config.env (mode 600):
  1. Telegram app id/hash (my.telegram.org) and an optional proxy
  2. Telegram login: phone, code, 2FA password - typed by the host, on the host's server
  3. instance bot token (@BotFather) and binding the host's chat via `/start <code>`
  4. secret key and API keys (generated)
  5. optional: mini-app PIN (stored encrypted)
Run again any time: Enter keeps the current value.
"""
from __future__ import annotations

import asyncio
import base64
import getpass
import os
import secrets
import sys
import time

import httpx
from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

from .config import CONFIG_FILE
from .netproxy import telethon_proxy

ORDER = ["TG_API_ID", "TG_API_HASH", "TG_PROXY", "TG_SESSION", "ALTYN_BOT_USERNAME",
         "NOTIFY_BOT_TOKEN", "NOTIFY_CHAT_ID", "BOT_CLAIM_CODE", "API_KEYS", "SECRET_KEY"]


def proxy_of(cfg: dict[str, str]) -> str:
    return os.environ.get("TG_PROXY") or cfg.get("TG_PROXY", "")


def load() -> dict[str, str]:
    cfg: dict[str, str] = {}
    if CONFIG_FILE.exists():
        for line in CONFIG_FILE.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, _, v = line.partition("=")
                cfg[k.strip()] = v.strip()
    return cfg


def save(cfg: dict[str, str]) -> None:
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    keys = ORDER + [k for k in cfg if k not in ORDER]
    text = "# written by `setup`; keep it secret\n" + "".join(f"{k}={cfg[k]}\n" for k in keys if k in cfg)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(text)
    os.chmod(tmp, 0o600)
    tmp.replace(CONFIG_FILE)


def ask(prompt: str, current: str = "", secret: bool = False) -> str:
    shown = ("(задано)" if secret else current) if current else ""
    q = f"{prompt}" + (f" [{shown}]" if shown else "") + ": "
    v = (getpass.getpass(q) if secret else input(q)).strip()
    return v or current


def yes(prompt: str, default: bool = True) -> bool:
    v = input(f"{prompt} [{'Y/n' if default else 'y/N'}]: ").strip().lower()
    return default if not v else v in ("y", "yes", "д", "да")


async def tg_login(cfg: dict[str, str]) -> None:
    print("\n== Вход в Telegram (номер, код и пароль вводишь ты, они никуда не отправляются) ==")
    client = TelegramClient(StringSession(), int(cfg["TG_API_ID"]), cfg["TG_API_HASH"],
                            proxy=telethon_proxy(proxy_of(cfg)))
    await client.connect()
    phone = input("Номер телефона (+7...): ").strip()
    await client.send_code_request(phone)
    code = input("Код из Telegram: ").strip()
    try:
        await client.sign_in(phone, code)
    except SessionPasswordNeededError:
        await client.sign_in(password=getpass.getpass("Облачный пароль (2FA): "))
    me = await client.get_me()
    cfg["TG_SESSION"] = client.session.save()
    print(f"Вошёл как {me.first_name} (@{me.username}).")
    await client.disconnect()


async def check_session(cfg: dict[str, str]) -> bool:
    from .session import to_telethon
    try:
        client = TelegramClient(StringSession(to_telethon(cfg["TG_SESSION"])), int(cfg["TG_API_ID"]),
                                cfg["TG_API_HASH"], proxy=telethon_proxy(proxy_of(cfg)))
        await client.connect()
        ok = await client.is_user_authorized()
        await client.disconnect()
        return ok
    except Exception as e:
        print("Проверка сессии не удалась:", e)
        return False


def open_db(cfg: dict[str, str]):
    os.environ.update({k: v for k, v in cfg.items()})
    from .config import Settings
    from .db import DB
    return DB(Settings().db_path)  # type: ignore[call-arg]


def bot_setup(cfg: dict[str, str]) -> None:
    print("\n== Бот инстанса (создай у @BotFather, он будет писать тебе о кодах, обновлениях, переводах) ==")
    token = ask("Токен бота", cfg.get("NOTIFY_BOT_TOKEN", ""), secret=True)
    if not token:
        print("Без бота: уведомлений, /pin и кнопок обновления не будет.")
        return
    proxy = proxy_of(cfg) or None
    with httpx.Client(timeout=60, proxy=proxy) as c:
        me = c.get(f"https://api.telegram.org/bot{token}/getMe").json()
        if not me.get("ok"):
            print("Токен не подошёл:", me.get("description"))
            return
        cfg["NOTIFY_BOT_TOKEN"] = token
        uname = me["result"]["username"]
        bound = cfg.get("NOTIFY_CHAT_ID") or open_db(cfg).get("owner_chat_id")
        if bound and not yes(f"Бот @{uname}: чат уже привязан ({bound}). Привязать заново?", False):
            return
        code = secrets.token_hex(3)
        cfg["BOT_CLAIM_CODE"] = code
        cfg.pop("NOTIFY_CHAT_ID", None)
        print(f"\nНапиши боту @{uname} сообщение:  /start {code}\nЖду до 3 минут...")
        offset, deadline = 0, time.time() + 180
        while time.time() < deadline:
            upd = c.get(f"https://api.telegram.org/bot{token}/getUpdates",
                        params={"timeout": 25, "offset": offset}).json()
            for u in upd.get("result", []):
                offset = u["update_id"] + 1
                m = u.get("message") or {}
                if (m.get("text") or "").strip() == f"/start {code}":
                    cfg["NOTIFY_CHAT_ID"] = str(m["chat"]["id"])
                    open_db(cfg).set("owner_chat_id", cfg["NOTIFY_CHAT_ID"])
                    c.post(f"https://api.telegram.org/bot{token}/sendMessage",
                           json={"chat_id": m["chat"]["id"], "text": "Чат привязан. Сервис будет писать сюда."})
                    c.get(f"https://api.telegram.org/bot{token}/getUpdates", params={"offset": offset})
                    print("Чат привязан.")
                    return
        print(f"Не дождался. Ничего страшного: после запуска напиши боту /start {code}.")


def keys_setup(cfg: dict[str, str]) -> None:
    if not cfg.get("SECRET_KEY"):
        cfg["SECRET_KEY"] = base64.b64encode(os.urandom(32)).decode()
    if not cfg.get("API_KEYS") or yes("Выпустить новые API-ключи (старые перестанут работать)?", False):
        read_key = secrets.token_urlsafe(24)
        full_key = secrets.token_urlsafe(24)
        cfg["API_KEYS"] = f"{read_key},{full_key}:read+card+transfer"
        print("\nAPI-ключи (сохрани и передай тому, кто будет ходить в API):")
        print(f"  только чтение:                 {read_key}")
        print(f"  чтение + реквизиты + переводы: {full_key}")


def pin_setup(cfg: dict[str, str]) -> None:
    has = bool(open_db(cfg).get("pin"))
    q = "ПИН мини-аппа уже сохранён. Заменить?" if has else "Задать ПИН мини-аппа сейчас? (можно позже командой /pin в боте)"
    if not yes("\n" + q, not has):
        return
    pin = getpass.getpass("ПИН мини-аппа Алтын: ").strip()
    if not pin.isdigit():
        print("ПИН — только цифры, пропускаю.")
        return
    from .secretbox import seal
    open_db(cfg).set("pin", seal(pin))
    print("ПИН сохранён (зашифрован).")


def main() -> int:
    cfg = load()
    print(f"Настройка Altyn API. Конфиг: {CONFIG_FILE}\n")
    print("== Приложение Telegram (my.telegram.org → API development tools) ==")
    cfg["TG_API_ID"] = ask("api_id", cfg.get("TG_API_ID", ""))
    cfg["TG_API_HASH"] = ask("api_hash", cfg.get("TG_API_HASH", ""), secret=True)
    if not os.environ.get("TG_PROXY"):  # under docker compose the egress proxy is set already
        cfg["TG_PROXY"] = ask("Прокси до Telegram, если нужен (socks5://host:port), Enter — без", cfg.get("TG_PROXY", ""))
    cfg.setdefault("ALTYN_BOT_USERNAME", "Altyn_Wallet_bot")
    save(cfg)

    if cfg.get("TG_SESSION") and asyncio.run(check_session(cfg)) and not yes("Сессия Telegram есть и работает. Войти заново?", False):
        pass
    else:
        asyncio.run(tg_login(cfg))
    save(cfg)

    bot_setup(cfg)
    save(cfg)
    keys_setup(cfg)
    save(cfg)
    pin_setup(cfg)
    port = os.environ.get("ALTYN_PORT") or "8080"
    print(f"\nГотово. Запуск: docker compose up -d   Проверка: curl http://127.0.0.1:{port}/health")
    return 0


if __name__ == "__main__":
    sys.exit(main())
