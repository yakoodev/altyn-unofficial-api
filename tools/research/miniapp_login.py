"""Research step 2: log into the Altyn mini-app backend with initData.

POST https://api.lk.altyn.one/auth/from-telegram/ {init_data} -> token (+ pin flag).
Prints only the response SHAPE (keys, types, lengths), never token values.
Saves the raw response to .secrets/miniapp-auth.json for the next steps.
"""
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import httpx

SECRETS = Path(__file__).resolve().parents[2] / ".secrets"
API = "https://api.lk.altyn.one"


def shape(v, depth=0):
    if isinstance(v, dict):
        return {k: shape(x, depth + 1) for k, x in v.items()}
    if isinstance(v, list):
        return [shape(v[0], depth + 1)] if v else []
    if isinstance(v, str):
        return f"str[{len(v)}]"
    return type(v).__name__ if v is not None else None


def main():
    url = json.loads((SECRETS / "altyn-webapp.json").read_text())["webview_url"]
    frag = urlparse(url).fragment
    init_data = unquote(parse_qs(frag)["tgWebAppData"][0]) if "tgWebAppData=" in frag else None
    if not init_data:
        init_data = parse_qs(frag).get("tgWebAppData", [None])[0]
    print("init_data length:", len(init_data or ""))

    r = httpx.post(f"{API}/auth/from-telegram/", json={"init_data": init_data}, timeout=20)
    print("status:", r.status_code)
    try:
        body = r.json()
    except Exception:
        print("non-json:", r.text[:300])
        return 1
    print("shape:", json.dumps(shape(body), ensure_ascii=False))
    (SECRETS / "miniapp-auth.json").write_text(json.dumps(body, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
