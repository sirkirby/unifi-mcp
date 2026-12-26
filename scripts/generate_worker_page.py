#!/usr/bin/env python3
"""Copy the home's control page into the Worker, which serves it to someone who is away from home, and the steps
for each bot into the Worker's command, which shows them too.

The files and the headers they are served with come from the home, so both serve the same page.
"""

from __future__ import annotations

import argparse
import base64
import json
import sys
from importlib import resources
from pathlib import Path

from unifi_mcp_home.page.server import EDITION, FILES, HEADERS, edition

WORKER = Path(__file__).resolve().parents[1] / "apps/worker"
# These say something about the server, not about the page.
OWN = {"Server"}


def render() -> dict[Path, str]:
    folder = resources.files("unifi_mcp_home.page").joinpath("files")
    files = {}
    for path, (name, kind) in FILES.items():
        content = folder.joinpath(name).read_bytes()
        picture = kind == "image/png"
        files[path] = {
            "type": kind if picture else f"{kind}; charset=utf-8",
            "base64" if picture else "text": base64.b64encode(content).decode() if picture else content.decode(),
        }
    files[EDITION] = {"type": "text/javascript; charset=utf-8", "text": edition()}
    headers = {name: value for name, value in HEADERS.items() if name not in OWN}
    return {
        WORKER / "worker/src/page-files.json": json.dumps(
            {"headers": headers, "files": files}, indent=2, ensure_ascii=False
        )
        + "\n",
        WORKER / "src/lib/bots.mjs": folder.joinpath("bots.js").read_text(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail when the copy is not the home's page")
    check = parser.parse_args().check
    old = {path: text for path, text in render().items() if not path.exists() or path.read_text() != text}
    for path, text in old.items():
        if check:
            print(f"{path.name} is not what the home's page has; run: make worker-page", file=sys.stderr)
        else:
            path.write_text(text)
            print(f"Wrote {path}")
    return 1 if check and old else 0


if __name__ == "__main__":
    sys.exit(main())
