"""The page's own process, which the supervisor keeps running."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

from unifi_mcp_home import settings as home
from unifi_mcp_home.page import access
from unifi_mcp_home.page.asks import AtHome
from unifi_mcp_home.page.door import Door
from unifi_mcp_home.page.operations import Operations
from unifi_mcp_home.page.server import serve
from unifi_mcp_home.supervisor import PAGE_CONFIG, PAGE_PORT, PAGE_STATUS, STATUS_FILE, read_status


def main() -> int:
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")
    config_dir = Path(os.environ.get(PAGE_CONFIG, home.CONFIG_DIR))
    status_file = Path(os.environ.get(PAGE_STATUS, STATUS_FILE))
    operations = Operations(config_dir, status=lambda: read_status(status_file))
    try:
        page = access.load(config_dir)
    except home.SettingsError as problem:
        print(problem, file=sys.stderr)
        return 1
    asyncio.run(serve(page, AtHome(Door(config_dir), operations), int(os.environ.get(PAGE_PORT, access.PORT))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
