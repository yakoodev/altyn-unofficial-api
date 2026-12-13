"""Research: POST {} to a processing start URL (opens the form; moves no money). Never submits.

usage: proc_start.py NAME URL
"""
import json
import sys

import httpx

from miniapp_explore import API, HDR, SECRETS, save


def main(name, url, *pairs):
    """pairs: key=value form fields (strings)."""
    token = json.loads((SECRETS / "miniapp-token.json").read_text())["token"]
    body = dict(p.split("=", 1) for p in pairs)
    with httpx.Client(base_url=API, headers={**HDR, "Authorization": f"Bearer {token}"}, timeout=40) as c:
        save(name, c.post(url, json=body))


if __name__ == "__main__":
    main(*sys.argv[1:])
