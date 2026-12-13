"""Research step 3: unlock with the PIN (ONE attempt) and dump read-only endpoints.

Needs .secrets/miniapp-auth.json (from miniapp_login.py) and .secrets/pin.txt.
Raw responses go to .secrets/explore/ (personal data!). stdout shows shapes only.
GET requests only, apart from the single check-pin call.
"""
import json
import sys
from pathlib import Path

import httpx

SECRETS = Path(__file__).resolve().parents[2] / ".secrets"
OUT = SECRETS / "explore"
API = "https://api.lk.altyn.one"
HDR = {"X-Brand-Slug": "altyn", "Accept": "application/json"}


def shape(v):
    if isinstance(v, dict):
        return {k: shape(x) for k, x in v.items()}
    if isinstance(v, list):
        return [shape(v[0]), f"...x{len(v)}"] if v else []
    if isinstance(v, str):
        return f"str[{len(v)}]"
    return type(v).__name__ if v is not None else None


def save(name, r):
    OUT.mkdir(parents=True, exist_ok=True)
    try:
        body = r.json()
    except Exception:
        body = {"_non_json": r.text[:2000]}
    (OUT / f"{name}.json").write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"--- {name}: {r.status_code}")
    print(json.dumps(shape(body), ensure_ascii=False)[:1500])
    return body


def main():
    auth = json.loads((SECRETS / "miniapp-auth.json").read_text(encoding="utf-8"))
    token = auth["session"]
    pin = (SECRETS / "pin.txt").read_text().strip()
    assert pin.isdigit(), "pin.txt must contain digits only"

    with httpx.Client(base_url=API, headers=HDR, timeout=20) as c:
        # check-pin answers 403 need_verify_pin=true on a fresh session: login unlock is verify-pin.
        r = c.post("/auth/verify-pin/", json={"pin_code": pin}, headers={"Authorization": f"Bearer {token}"})
        body = save("verify-pin", r)
        if r.status_code >= 400:
            print("PIN rejected or error: stopping, no retry")
            return 2
        for k in ("access", "token", "session", "access_token"):
            if isinstance(body, dict) and isinstance(body.get(k), str):
                token = body[k]
                break
        (SECRETS / "miniapp-token.json").write_text(json.dumps({"token": token}), encoding="utf-8")
        h = {"Authorization": f"Bearer {token}"}

        for name, path in [
            ("profile", "/profile/me/"),
            ("accounts", "/account/"),
            ("transactions", "/transaction/"),
            ("tx-methods", "/transaction/filters/methods/"),
            ("crypto-addresses", "/crypto-addresses/"),
            ("limits", "/conditions/limits/"),
            ("tariffs", "/conditions/tariffs/"),
            ("feature-flags", "/lk/feature-flags/"),
            ("notif-unread", "/notification/unread-count/"),
            ("pin-status", "/auth/pin-status/"),
        ]:
            b = save(name, c.get(path, headers=h))
            if name == "accounts":
                items = b.get("results", b) if isinstance(b, dict) else b
                for i, acc in enumerate(items if isinstance(items, list) else []):
                    if isinstance(acc, dict) and acc.get("id"):
                        save(f"account-{i}", c.get(f"/account/{acc['id']}/", headers=h))
            if name == "transactions":
                items = b.get("results", b.get("items")) if isinstance(b, dict) else b
                if isinstance(items, list) and items and isinstance(items[0], dict) and items[0].get("id"):
                    save("transaction-0", c.get(f"/transaction/{items[0]['id']}/", headers=h))
    return 0


if __name__ == "__main__":
    sys.exit(main())
