"""Research step 4: card requisites reveal flow (ONE PIN attempt).

GET /lk/cards/{id}/iframe/ -> challenge pin_verification
POST /lk/cards/verify-pin/ {card_id, pin_code} -> iframe_url (provider page with PAN/CVV)
Then GET the iframe page and save it. Values never printed, only shapes.
"""
import json
import sys

import httpx

from miniapp_explore import API, HDR, OUT, SECRETS, save


def main(card_id: str):
    token = json.loads((SECRETS / "miniapp-token.json").read_text())["token"]
    pin = (SECRETS / "pin.txt").read_text().strip()
    with httpx.Client(base_url=API, headers={**HDR, "Authorization": f"Bearer {token}"}, timeout=20) as c:
        r = c.post("/lk/cards/verify-pin/", json={"card_id": int(card_id), "pin_code": pin})
        body = save("card-verify-pin", r)
        if r.status_code >= 400:
            print("stopping, no retry")
            return 2
        url = body.get("iframe_url") if isinstance(body, dict) else None
        if not url:
            again = save("card-iframe-after", c.get(f"/lk/cards/{card_id}/iframe/"))
            url = again.get("iframe_url")
        if not url:
            print("no iframe_url")
            return 3
        from urllib.parse import urlparse
        print("iframe host:", urlparse(url).netloc, "path:", urlparse(url).path)
        page = httpx.get(url, timeout=20, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (Linux; Android 14) Telegram"})
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "card-iframe-page.html").write_text(page.text, encoding="utf-8")
        print("iframe page:", page.status_code, len(page.text), "bytes ->", "explore/card-iframe-page.html")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
