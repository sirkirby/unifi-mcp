"""The container's commands: ``run`` is its main process, ``page`` gets a person back into the control page, ``setup``
asks for the settings without it, and ``status`` and ``health`` report on it."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

from unifi_mcp_home import settings as home
from unifi_mcp_home.page.terminal import PageQuestions
from unifi_mcp_home.setup import Setup, Terminal
from unifi_mcp_home.supervisor import Supervisor, read_status
from unifi_mcp_home.web import plain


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


def _print_status() -> int:
    status = read_status()
    if status is None:
        print("Not running.")
        return 1
    print(f"{status['state'].capitalize()}{': ' + status['detail'] if status['detail'] else ''}")
    if status["location"]:
        print(f"Location: {plain(status['location'])}")
    for name, options in status["products"].items():
        state = status["processes"].get(name, {}).get("state", "not started")
        print(f"  {name}: {state}, {home.allowed(name, **options)}")
    if "relay" in status["processes"]:
        print(f"  relay: {status['processes']['relay']['state']}")
    if page := status.get("page"):
        print(f"  control page: {page['state']}, {page.get('url') or page.get('detail')}")
    return 0


def _ask(command: str) -> int:
    """Run one of the commands that ask questions."""
    if not sys.stdin.isatty():
        print(f"This asks questions, so it needs a terminal: docker exec -it unifi-mcp {command}", file=sys.stderr)
        return 1

    def stop(*_: object) -> None:
        raise KeyboardInterrupt

    # asyncio's own handler waits for the next await, which a question never reaches: with it, Ctrl-C at a
    # question would be ignored and the answers after it saved.
    signal.signal(signal.SIGINT, stop)
    try:
        if command == "page":
            return PageQuestions(Terminal()).run()
        return asyncio.run(Setup(Terminal(), status=read_status).run())
    except (KeyboardInterrupt, EOFError):
        print(f"\nStopped. Run {command} again to finish.")
        return 1
    except home.SettingsError as problem:
        print(problem)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="unifi-mcp-home", description=__doc__)
    parser.add_argument("command", nargs="?", default="run", choices=("run", "setup", "page", "status", "health"))
    command = parser.parse_args(argv).command
    if command == "status":
        return _print_status()
    if command == "health":
        # Waiting for setup is healthy: nothing is wrong yet. Servers that never
        # become ready are not; the image's start period covers a normal start.
        status = read_status()
        if status is None:
            return 1
        # A relay that keeps stopping is always about to connect.
        steady = not status["processes"].get("relay", {}).get("restarts")
        return 0 if status["state"] in ("connected", "waiting") or (status["state"] == "connecting" and steady) else 1
    os.umask(0o077)
    if problem := _unwritable(home.CONFIG_DIR):
        print(problem, file=sys.stderr)
        return 1
    if command in ("setup", "page"):
        return _ask(command)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s: %(message)s")
    asyncio.run(_run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
