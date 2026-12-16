"""The wizard on a clean server: no config, no database, nothing in the environment."""
import os
import subprocess
import sys
from pathlib import Path

WIZARD = """
import builtins, getpass
from app import setup as s

async def login(cfg):
    cfg["TG_SESSION"] = "session"
s.tg_login = login
s.open_db({"TG_API_ID": "1"})  # bot_setup opens the database before the keys exist
answers = {"api_id": "1", "api_hash": "hash", "Токен бота": "", "ПИН мини-аппа": "4321"}
def reply(prompt=""):
    return next((v for k, v in answers.items() if prompt.startswith(k)), "")
builtins.input = getpass.getpass = reply
assert s.main() == 0
"""
CHECK = """
import os
from app.config import settings
from app.db import DB
from app.secretbox import unseal
assert settings.tg_session == "session" and len(settings.keys) == 2
assert unseal(DB(settings.db_path).get("pin")) == "4321"
import app.main
"""


def test_wizard_from_scratch(tmp_path):
    known = ("TG_", "API_KEYS", "SECRET_KEY", "NOTIFY_", "BOT_", "ALTYN_", "DATA_DIR")
    env = {k: v for k, v in os.environ.items() if not k.startswith(known)}
    env |= {"DATA_DIR": str(tmp_path), "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(Path(__file__).parents[1])}
    for script in (WIZARD, CHECK):  # separate processes, as `setup` and the service are
        r = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
