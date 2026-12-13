"""Updates by git tag, only after the host presses "Update" in the instance bot.

The image runs the code it was built with (/opt/altyn). An approved release is checked out
into /data/src (a git clone in the data volume) and the process exits; Docker's restart
policy starts it again and the entrypoint runs /data/src. If requirements.txt changed,
dependencies are installed into /data/pydeps first.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import subprocess
from pathlib import Path

from .config import settings
from .fmt import esc, now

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
    def __init__(self, db, notify, edit=None):
        self.db, self.notify = db, notify
        self.edit = edit or (lambda *a, **k: asyncio.sleep(0))

    def _text(self, cur: str, tag: str, diff: str, status: str) -> str:
        return (f"🆕 <b>Altyn API {esc(tag)}</b> (сейчас {esc(cur)})\n\n"
                f"<blockquote expandable>{esc(diff)}</blockquote>\n\n{status}")

    async def check(self, manual: bool = False):
        cur = current_version()
        try:
            tag = await asyncio.to_thread(latest_tag)
        except Exception as e:
            log.warning("update check failed: %s", e)
            return f"⚠️ Проверка обновлений не удалась: <code>{esc(str(e)[-300:])}</code>" if manual else None
        if not tag or (_ver(cur) and _ver(tag) <= _ver(cur)):  # type: ignore[operator]
            return f"✅ Обновлений нет, стоит <b>{esc(cur)}</b>." if manual else None
        if not manual and self.db.get("update_offered") == tag:
            return None
        if not manual and self.db.get("update_skipped") == tag:
            return None
        try:
            diff = await asyncio.to_thread(changes, cur, tag)
        except Exception as e:
            diff = f"(список изменений не получен: {e})"
        self.db.set("update_diff", json.dumps({"tag": tag, "cur": cur, "diff": diff}, ensure_ascii=False))
        mid = await self.notify(self._text(cur, tag, diff, "Код поменяется только после твоего нажатия."),
                                [("⬇️ Обновить", f"upd:{tag}"), ("⏭ Пропустить", f"skip:{tag}")])
        if mid:  # not delivered (no owner chat yet) -> offer again on the next check
            self.db.set("update_offered", tag)
            self.db.set("update_msg", f"{tag}:{mid}")
        return None

    def _offer(self, tag: str) -> tuple[str, str, str]:
        d = json.loads(self.db.get("update_diff") or "{}")
        return d.get("cur", current_version()), tag, d.get("diff", "") if d.get("tag") == tag else ""

    async def loop(self) -> None:
        await self._report_restart()
        await asyncio.sleep(30)
        while True:
            await self.check()
            await asyncio.sleep(settings.update_check_hours * 3600)

    async def _report_restart(self) -> None:
        """After an approved update restarted us, finish that update's message."""
        raw = self.db.get("update_installing")
        if not raw:
            return
        self.db.delete("update_installing")
        tag, _, mid = raw.partition(":")
        cur, _, diff = self._offer(tag)
        ok = current_version() == tag
        status = (f"✅ <b>Обновлено до {esc(tag)}</b>, сервис работает · {now()}" if ok else
                  f"⚠️ После перезапуска работает <b>{esc(current_version())}</b>, а не {esc(tag)}. "
                  f"Откат: <code>docker compose run --rm altyn-api rollback</code>")
        await self.edit(int(mid) if mid else None, self._text(cur, tag, diff, status))

    async def approve(self, tag: str, mid: int = 0) -> None:
        cur, _, diff = self._offer(tag)
        await self.edit(mid, self._text(cur, tag, diff, f"⬇️ <b>Ставлю {esc(tag)}…</b> · {now()}"))
        try:
            await asyncio.to_thread(install, tag)
        except Exception as e:
            await self.edit(mid, self._text(cur, tag, diff,
                            f"⚠️ <b>Не удалось:</b> <code>{esc(str(e)[-300:])}</code>\nРаботаю на {esc(cur)}."),
                            [("🔁 Ещё раз", f"upd:{tag}"), ("⏭ Пропустить", f"skip:{tag}")])
            return
        self.db.set("update_installing", f"{tag}:{mid}")
        await self.edit(mid, self._text(cur, tag, diff, f"🔄 <b>Перезапускаюсь на {esc(tag)}…</b> · {now()}"))
        asyncio.get_running_loop().call_later(2, os._exit, 0)  # restart policy brings us back

    async def skip(self, tag: str, mid: int = 0) -> None:
        self.db.set("update_skipped", tag)
        cur, _, diff = self._offer(tag)
        await self.edit(mid, self._text(cur, tag, diff,
                        f"⏭ <b>Пропущено.</b> Следующую версию предложу сам, /update — проверить сейчас."))
