"""Settings from environment. The setup wizard writes them to /data/config.env."""
from __future__ import annotations

import os
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
CONFIG_FILE = DATA_DIR / "config.env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", str(CONFIG_FILE)), extra="ignore",
                                      hide_input_in_errors=True)  # no secrets in logs

    # Telegram user session of the account owner. Lives only on the host's server.
    tg_api_id: int
    tg_api_hash: str
    tg_session: str  # Telethon StringSession (GramJS strings are converted on start)
    # Optional proxy for Telegram (MTProto and Bot API): socks5://host:port or http://host:port
    tg_proxy: str = ""

    # Altyn bot: username, or empty to auto-detect among bot dialogs by name.
    altyn_bot_username: str = "Altyn_Wallet_bot"
    miniapp_api: str = "https://api.lk.altyn.one"

    # API access keys, comma-separated. A key may carry scopes: "key:read+card+transfer".
    # Without scopes a key gets "read". "card" = card requisites; "transfer" = transfers.
    api_keys: str

    # AES-256-GCM key for PIN, card requisites and personal data (32 bytes, base64).
    secret_key: str

    # This instance's own bot that talks to the account owner.
    notify_bot_token: str = ""
    notify_chat_id: int = 0
    bot_claim_code: str = ""  # one-time code for `/start <code>` that binds the owner's chat

    # Updates: releases are git tags of this repo; installed only after the owner's button.
    repo_url: str = "https://github.com/yakoodev/altyn-unofficial-api.git"
    update_check_hours: int = 6

    data_dir: Path = DATA_DIR
    code_ttl_seconds: int = 300
    poll_seconds: int = 60
    timezone: str = "Europe/Moscow"  # for times in bot messages

    @property
    def keys(self) -> dict[str, set[str]]:
        out: dict[str, set[str]] = {}
        for item in self.api_keys.split(","):
            item = item.strip()
            if not item:
                continue
            key, _, scopes = item.partition(":")
            out[key] = set(scopes.split("+")) if scopes else {"read"}
            out[key].add("read")
        return out

    @property
    def db_path(self) -> Path:
        return self.data_dir / "altyn.sqlite3"


def __getattr__(name: str):
    """`settings` is read on first use: the wizard imports this module before any config exists."""
    if name == "settings":
        globals()["settings"] = value = Settings()  # type: ignore[call-arg]
        return value
    raise AttributeError(name)
