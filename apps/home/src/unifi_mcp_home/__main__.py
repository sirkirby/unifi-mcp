"""``run`` is the container's main process; ``setup`` asks for its settings; ``status`` and ``health`` report on it."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path

from unifi_mcp_home import settings as home
from unifi_mcp_home.setup import Setup, Terminal
from unifi_mcp_home.supervisor import STATUS_FILE, Supervisor
from unifi_mcp_home.web import plain

STALE_AFTER = 30


def _unwritable(config_dir: Path) -> str | None:
    if config_dir.is_dir() and os.access(config_dir, os.R_OK | os.W_OK | os.X_OK):
        return None
    return (
        f"This container cannot write to {config_dir}. Mount a named volume there "
        f"(-v unifi-mcp:{config_dir}), or give your folder to user {os.getuid()}."
    )


async def _run() -> None:
    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    for number in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(number, task.cancel)
    try:
        await Supervisor().run()
    except asyncio.CancelledError:
        logging.getLogger("unifi-mcp-home").info("Stopped")


def _status() -> dict | None:
    try:
        status = json.loads(STATUS_FILE.read_text())
    except (OSError, ValueError):
        return None
    return status if time.time() - status["updated"] < STALE_AFTER else None


def _print_status() -> int:
    status = _status()
    if status is None:
        print("Not running.")
        return 1
    print(f"{status['state'].capitalize()}{': ' + status['detail'] if status['detail'] else ''}")
    if status["location"]:
        print(f"Location: {plain(status['location'])}")
    for name, options in status["products"].items():
        state = status["processes"].get(name, {}).get("state", "not started")
        allowed = "can look and change" if options["changes"] else "can only look"
        if name == "access" and options["changes"]:
            allowed += ", and unlock doors" if options["doors"] else ", but not unlock doors"
        print(f"  {name}: {state}, {allowed}")
    if "relay" in status["processes"]:
        print(f"  relay: {status['processes']['relay']['state']}")
    return 0


def _setup() -> int:
    if not sys.stdin.isatty():
        print("Setup asks questions, so it needs a terminal: docker exec -it unifi-mcp setup", file=sys.stderr)
        return 1

    def stop(*_: object) -> None:
        raise KeyboardInterrupt

    # asyncio's own handler waits for the next await, which a question never reaches: with it, Ctrl-C at a
    # question would be ignored and the answers after it saved.
    signal.signal(signal.SIGINT, stop)
    try:
        return asyncio.run(Setup(Terminal(), status=_status).run())
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Run setup again to finish.")
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="unifi-mcp-home", description=__doc__)
    parser.add_argument("command", nargs="?", default="run", choices=("run", "setup", "status", "health"))
    command = parser.parse_args(argv).command
    if command == "status":
        return _print_status()
    if command == "health":
        # Waiting for setup is healthy: nothing is wrong yet. Servers that never
        # become ready are not; the image's start period covers a normal start.
        status = _status()
        if status is None:
            return 1
        # A relay that keeps stopping is always about to connect.
        steady = not status["processes"].get("relay", {}).get("restarts")
        return 0 if status["state"] in ("connected", "waiting") or (status["state"] == "connecting" and steady) else 1
    os.umask(0o077)
    if problem := _unwritable(home.CONFIG_DIR):
        print(problem, file=sys.stderr)
        return 1
    if command == "setup":
        return _setup()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")
    asyncio.run(_run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
