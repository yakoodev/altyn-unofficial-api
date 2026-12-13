"""Settings from environment (see .env.example)."""
from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Telegram user session of the account owner. Lives only on the host's server.
    tg_api_id: int
    tg_api_hash: str
    tg_session: str  # Telethon StringSession (GramJS strings are converted on start)
    # Optional SOCKS5 proxy for Telegram (MTProto and Bot API), e.g. socks5://host:1080
    tg_proxy: str = ""

    # Altyn bot: username, or empty to auto-detect among bot dialogs by name.
    altyn_bot_username: str = ""
    miniapp_api: str = "https://api.lk.altyn.one"

    # API access keys, comma-separated. A key may carry scopes: "key:read+card".
    # Without scopes a key gets "read". "card" = card requisites and personal data.
    api_keys: str

    # AES-256-GCM key for PIN, card requisites and personal data (32 bytes, base64).
    secret_key: str

    # This instance's own bot that talks to the account owner (optional but recommended).
    notify_bot_token: str = ""
    notify_chat_id: int = 0

    data_dir: Path = Path("/data")
    code_ttl_seconds: int = 300
    poll_seconds: int = 60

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


settings = Settings()  # type: ignore[call-arg]
