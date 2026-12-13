"""One-off research: open the Altyn mini-app from the owner's Telegram session.

Reads .secrets/owner-session.json (GramJS StringSession + api id/hash + bot username),
asks Telegram for the mini-app URL and writes it to .secrets/altyn-webapp.json.
Read-only: sends no messages, presses nothing. Secrets are never printed.
"""
import asyncio
import base64
import ipaddress
import json
import os
import struct
from urllib.parse import urlparse
import sys
import time
from pathlib import Path

from telethon import TelegramClient, functions, types
from telethon.sessions import StringSession

SECRETS = Path(__file__).resolve().parents[2] / ".secrets"


def pick(d, *names):
    for n in names:
        if d.get(n):
            return d[n]
    raise KeyError(f"none of {names} in owner-session.json (keys: {sorted(d)})")


def gramjs_to_telethon(s: str) -> str:
    """GramJS StringSession -> Telethon StringSession."""
    if s.startswith("1"):
        s = s[1:]
    raw = base64.b64decode(s + "=" * (-len(s) % 4), altchars=b"-_" if ("-" in s or "_" in s) else None)
    dc_id = raw[0]
    (addr_len,) = struct.unpack(">H", raw[1:3])
    addr = raw[3:3 + addr_len].decode()
    (port,) = struct.unpack(">H", raw[3 + addr_len:5 + addr_len])
    key = raw[5 + addr_len:]
    if len(key) != 256:
        raise ValueError(f"unexpected auth key length {len(key)}")
    ip = ipaddress.ip_address(addr).packed
    packed = struct.pack(f">B{len(ip)}sH256s", dc_id, ip, port, key)
    return "1" + base64.urlsafe_b64encode(packed).decode("ascii")


async def main():
    cfg = json.loads((SECRETS / "owner-session.json").read_text(encoding="utf-8"))
    sess = pick(cfg, "session", "stringSession", "string_session", "encryptedSessionDecrypted")
    api_id = int(pick(cfg, "TG_API_ID", "apiId", "api_id"))
    api_hash = pick(cfg, "TG_API_HASH", "apiHash", "api_hash")
    try:
        bot_username = pick(cfg, "ALTYN_BOT_USERNAME", "altynBotUsername", "botUsername", "bot_username").lstrip("@")
    except KeyError:
        bot_username = None

    if not sess.startswith("1") or len(sess) < 300:
        tele = sess  # maybe already Telethon format
    else:
        tele = gramjs_to_telethon(sess)

    proxy = None
    if os.environ.get("TG_PROXY"):  # e.g. socks5://host.docker.internal:11080
        u = urlparse(os.environ["TG_PROXY"])
        proxy = ("socks5", u.hostname, u.port, True, u.username, u.password)
    client = TelegramClient(StringSession(tele), api_id, api_hash, proxy=proxy)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            print("NOT AUTHORIZED: session is dead")
            return 2
        me = await client.get_me()
        print(f"logged in as id={me.id} username={me.username}")

        if not bot_username:
            # Look only at dialog titles of bots, never at other chats' messages.
            found = []
            async for d in client.iter_dialogs():
                e = d.entity
                if isinstance(e, types.User) and e.bot:
                    name = f"{e.username or ''} {e.first_name or ''}".lower()
                    if "altyn" in name or "алтын" in name:
                        found.append(e.username)
            print("altyn bot candidates:", found)
            if not found:
                return 3
            bot_username = found[0]
        bot = await client.get_input_entity(bot_username)
        full = await client(functions.users.GetFullUserRequest(bot))
        user = full.users[0]
        info = full.full_user.bot_info
        menu = getattr(info, "menu_button", None)
        has_main = bool(getattr(user, "bot_has_main_app", False))
        menu_url = getattr(menu, "url", None)
        print(f"bot={bot_username} has_main_app={has_main} menu_button={type(menu).__name__} "
              f"menu_text={getattr(menu, 'text', None)!r}")
        print("description:", (info.description or "")[:300].replace("\n", " | "))
        cmds = [(c.command, c.description) for c in (info.commands or [])]
        print("commands:", cmds)

        result = None
        if has_main:
            result = await client(functions.messages.RequestMainWebViewRequest(
                peer=bot, bot=bot, platform="android"))
        elif menu_url:
            result = await client(functions.messages.RequestWebViewRequest(
                peer=bot, bot=bot, platform="android", url=menu_url, from_bot_menu=True))
        else:
            print("no main app and no menu-button URL: look for web_app buttons in bot messages")

        out = {
            "bot": bot_username,
            "has_main_app": has_main,
            "menu_button": type(menu).__name__ if menu else None,
            "menu_url": menu_url,
            "webview_url": getattr(result, "url", None),
            "fetched_at": int(time.time()),
        }
        (SECRETS / "altyn-webapp.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
        url = out["webview_url"] or ""
        print("webview url host:", url.split("#")[0].split("?")[0] if url else None)
        print("saved .secrets/altyn-webapp.json")
    finally:
        await client.disconnect()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
