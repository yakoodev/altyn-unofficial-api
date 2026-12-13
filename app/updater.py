"""Updates by git tag, only after the host presses "Update" in the instance bot.

The image runs the code it was built with (/opt/altyn). An approved release is checked out
into /data/src (a git clone in the data volume) and the process exits; Docker's restart
policy starts it again and the entrypoint runs /data/src. If requirements.txt changed,
dependencies are installed into /data/pydeps first.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import subprocess
from pathlib import Path

from .config import settings

log = logging.getLogger("altyn.update")

APP_DIR = Path(__file__).resolve().parents[1]
SRC = settings.data_dir / "src"
PYDEPS = settings.data_dir / "pydeps"
TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")


def current_version() -> str:
    f = APP_DIR / "VERSION"
    return f.read_text().strip() if f.exists() else "dev"


def _ver(tag: str) -> tuple[int, int, int] | None:
    m = TAG_RE.match(tag)
    return tuple(int(x) for x in m.groups()) if m else None  # type: ignore[return-value]


def _git(*args: str, cwd: Path | None = None) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "HOME": os.environ.get("HOME", "/tmp")}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True,
                          capture_output=True, text=True, timeout=120).stdout


def latest_tag() -> str | None:
    out = _git("ls-remote", "--tags", "--refs", settings.repo_url)
    tags = [ln.split("refs/tags/")[1] for ln in out.splitlines() if "refs/tags/" in ln]
    tags = [t for t in tags if _ver(t)]
    return max(tags, key=_ver) if tags else None  # type: ignore[arg-type]


def _ensure_clone() -> None:
    if not (SRC / ".git").exists():
        _git("clone", "--quiet", settings.repo_url, str(SRC))
    _git("fetch", "--quiet", "--tags", "--force", "origin", cwd=SRC)


def changes(cur: str, new: str) -> str:
    _ensure_clone()
    try:
        log_ = _git("log", "--oneline", "--no-decorate", f"{cur}..{new}", cwd=SRC).strip().splitlines()
    except subprocess.CalledProcessError:
        log_ = []
    lines = log_[:15] + ([f"... и ещё {len(log_) - 15}"] if len(log_) > 15 else [])
    text = "\n".join(lines)
    if settings.repo_url.startswith("https://github.com/"):
        text += f"\n\nВсе изменения: {settings.repo_url.removesuffix('.git')}/compare/{cur}...{new}"
    return text


def _req_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


def install(tag: str) -> None:
    """Check out `tag` into /data/src and install changed dependencies. Raises on failure."""
    if not _ver(tag):
        raise ValueError("bad tag")
    _ensure_clone()
    _git("checkout", "--quiet", "--force", tag, cwd=SRC)
    new_req = SRC / "requirements.txt"
    if _req_hash(new_req) != _req_hash(APP_DIR / "requirements.txt"):
        subprocess.run(["pip", "install", "--quiet", "--no-cache-dir", "--upgrade", "--target", str(PYDEPS),
                        "-r", str(new_req)], check=True, timeout=600)
    (settings.data_dir / "approved_version").write_text(tag)


class Updater:
    def __init__(self, db, notify):
        self.db, self.notify = db, notify

    async def check(self, manual: bool = False) -> str | None:
        cur = current_version()
        try:
            tag = await asyncio.to_thread(latest_tag)
        except Exception as e:
            log.warning("update check failed: %s", e)
            return f"Проверка обновлений не удалась: {e}" if manual else None
        if not tag or (_ver(cur) and _ver(tag) <= _ver(cur)):  # type: ignore[operator]
            return f"Обновлений нет, стоит {cur}." if manual else None
        if not manual and self.db.get("update_offered") == tag:
            return None
        if not manual and self.db.get("update_skipped") == tag:
            return None
        try:
            diff = await asyncio.to_thread(changes, cur, tag)
        except Exception as e:
            diff = f"(список изменений не получен: {e})"
        sent = await self.notify(f"Вышла новая версия Altyn API: {tag} (сейчас {cur}).\n\n{diff}\n\n"
                                 "Код поменяется только после твоего нажатия.",
                                 [("Обновить", f"upd:{tag}"), ("Пропустить", f"skip:{tag}")])
        if sent:  # not delivered (no owner chat yet) -> offer again on the next check
            self.db.set("update_offered", tag)
        return None

    async def loop(self) -> None:
        await asyncio.sleep(30)
        while True:
            await self.check()
            await asyncio.sleep(settings.update_check_hours * 3600)

    async def approve(self, tag: str) -> str:
        try:
            await asyncio.to_thread(install, tag)
        except Exception as e:
            return f"Обновление до {tag} не удалось: {e}. Работаю на старой версии."
        asyncio.get_running_loop().call_later(2, os._exit, 0)  # restart policy brings us back
        return f"Ставлю {tag}, перезапускаюсь. Через минуту проверь /status."

    async def skip(self, tag: str) -> str:
        self.db.set("update_skipped", tag)
        return f"{tag} пропущен. Следующую версию предложу, когда выйдет. /update — проверить вручную."
