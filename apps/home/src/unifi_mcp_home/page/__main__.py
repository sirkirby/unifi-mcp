"""The page's own process, which the supervisor keeps running."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

from unifi_mcp_home import login_state
from unifi_mcp_home import settings as home
from unifi_mcp_home.page import access
from unifi_mcp_home.page.asks import AtHome
from unifi_mcp_home.page.away import AwayLink
from unifi_mcp_home.page.door import Door
from unifi_mcp_home.page.operations import Operations
from unifi_mcp_home.page.server import serve
from unifi_mcp_home.supervisor import PAGE_CONFIG, PAGE_PORT, PAGE_STATUS, STATUS_FILE, read_status


def main() -> int:
    os.umask(0o077)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")
    config_dir = Path(os.environ.get(PAGE_CONFIG, home.CONFIG_DIR))
    status_file = Path(os.environ.get(PAGE_STATUS, STATUS_FILE))
    try:
        page = access.load(config_dir)
    except home.SettingsError as problem:
        print(problem, file=sys.stderr)
        return 1
    login_state.share_turns(config_dir)
    asyncio.run(_run(page, config_dir, status_file))
    return 0


async def _run(page: access.PageSettings, config_dir: Path, status_file: Path) -> None:
    link = AwayLink(config_dir)
    operations = Operations(config_dir, status=lambda: read_status(status_file), away=link)
    away = asyncio.create_task(link.run(operations))
    try:
        await serve(page, AtHome(Door(config_dir), operations), int(os.environ.get(PAGE_PORT, access.PORT)))
    finally:
        away.cancel()


if __name__ == "__main__":
    sys.exit(main())
