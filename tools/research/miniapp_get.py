"""Research helper: GET (only GET) one or more API paths with the saved mini-app token.

usage: miniapp_get.py NAME=/path/ [NAME=/path/ ...]
Raw bodies -> .secrets/explore/NAME.json, shapes -> stdout.
"""
import json
import sys
from pathlib import Path

import httpx

from miniapp_explore import API, HDR, OUT, SECRETS, save  # noqa: F401


def main(args):
    token = json.loads((SECRETS / "miniapp-token.json").read_text())["token"]
    with httpx.Client(base_url=API, headers={**HDR, "Authorization": f"Bearer {token}"}, timeout=20) as c:
        for a in args:
            name, _, path = a.partition("=")
            save(name, c.get(path))


if __name__ == "__main__":
    main(sys.argv[1:])
