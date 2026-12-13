"""Live check of app.miniapp against the real backend with a saved token (no Telegram needed).
Prints shapes and counts only."""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.db import DB  # noqa: E402
from app.miniapp import MiniApp  # noqa: E402

SECRETS = Path(__file__).resolve().parents[2] / ".secrets"


async def main():
    db = DB(Path("/tmp/altyn-live.sqlite3"))
    m = MiniApp(db, reader=None)
    m.set_pin((SECRETS / "pin.txt").read_text().strip())
    m.token = json.loads((SECRETS / "miniapp-token.json").read_text())["token"]
    m.state = "ok"
    accs = await m.accounts()
    print("accounts:", [(a["currency"], "balance" in a) for a in accs])
    page = await m.transactions()
    print("transactions:", len(page["results"]), "next:", bool(page.get("next")))
    tx = await m.transaction(page["results"][0]["token"])
    print("tx detail keys:", sorted(tx)[:12], "...")
    cards = await m.cards()
    print("cards:", [(c["last_4_digits"], c["effective_status"]) for c in cards])
    for coin, net in (("usdt", None), ("usdt", "TON"), ("usdc", None), ("usdc", "BEP20")):
        d = await m.deposit_crypto(coin, net)
        print(f"deposit {coin}/{net}: net={d['network']} addr_len={len(d['address'])} rate={d['rate_rub']} nets={d['networks']}")
    print("limits deposit groups:", len(await m.limits("deposit")))
    r = await m.receipt(page["results"][0]["token"])
    print("receipt:", r.status_code, r.headers.get("content-type"), len(r.content))


asyncio.run(main())
