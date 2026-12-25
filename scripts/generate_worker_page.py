#!/usr/bin/env python3
"""Copy the home's control page into the Worker, which serves it to someone who is away from home.

The files and the headers they are served with come from the home, so both serve the same page.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from importlib import resources
from pathlib import Path

from unifi_mcp_home.page.server import FILES, HEADERS

OUTPUT = Path(__file__).resolve().parents[1] / "apps/worker/worker/src/page-files.json"
# These say something about the server, not about the page.
OWN = {"Server"}


def render() -> str:
    folder = resources.files("unifi_mcp_home.page").joinpath("files")
    files = {}
    for path, (name, kind) in FILES.items():
        content = folder.joinpath(name).read_bytes()
        picture = kind == "image/png"
        files[path] = {
            "type": kind if picture else f"{kind}; charset=utf-8",
            "base64" if picture else "text": base64.b64encode(content).decode() if picture else content.decode(),
        }
    headers = {name: value for name, value in HEADERS.items() if name not in OWN}
    return json.dumps({"headers": headers, "files": files}, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail when the copy is not the home's page")
    check = parser.parse_args().check
    wanted = render()
    if OUTPUT.exists() and OUTPUT.read_text() == wanted:
        return 0
    if check:
        print(f"{OUTPUT.name} is not the home's page; run: make worker-page", file=sys.stderr)
        return 1
    OUTPUT.write_text(wanted)
    print(f"Wrote {OUTPUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
