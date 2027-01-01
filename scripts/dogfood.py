#!/usr/bin/env python3
"""Keep the plugins a maintainer runs from this checkout current.

Claude Code reads a folder marketplace in place at each session start, so an up-to-date
checkout is enough. Codex runs a copy that only `codex plugin add` replaces. `make dogfood`
pulls main, refreshes the Codex copies and installs a post-merge hook that repeats the
refresh after every later pull.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARKETPLACE = "unifi-plugins"
HOOK_MARK = "scripts/dogfood.py"
HOOK = f"""#!/bin/sh
# Installed by `make dogfood`; delete this file to stop refreshing after a pull.
[ -f {HOOK_MARK} ] || exit 0
exec uv run --no-project --quiet python {HOOK_MARK} --hook
"""


def git(*args: str) -> str:
    done = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def same_folder(path: str | None) -> bool:
    return bool(path) and Path(path).expanduser().resolve() == ROOT


def install_hook() -> str:
    hook = Path(git("rev-parse", "--path-format=absolute", "--git-path", "hooks")) / "post-merge"
    if hook.exists():
        # Rewrite only the hook this script wrote; one someone edited is theirs.
        current = hook.read_text(encoding="utf-8")
        if current == HOOK:
            return "Git hook: refreshes after every pull of main"
        if f"{HOOK_MARK} --hook" in current:
            return f"Git hook: {hook} runs the refresh among its own commands; left as it is"
        return f"Git hook: not installed, {hook} already exists. Add this to it: python {HOOK_MARK} --hook"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(HOOK, encoding="utf-8")
    hook.chmod(0o755)
    return "Git hook: refreshes after every pull of main"


def claude_status() -> str:
    config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    known = config / "plugins" / "known_marketplaces.json"
    entry = json.loads(known.read_text(encoding="utf-8")).get(MARKETPLACE, {}) if known.is_file() else {}
    if same_folder(entry.get("source", {}).get("path")):
        return "Claude Code: reads this folder, so new sessions are current"
    return f"Claude Code: does not use this folder; run: claude plugin marketplace add {ROOT}"


def refresh_codex() -> tuple[list[str], bool]:
    """Replace the copy of every enabled plugin Codex installed from this folder."""
    config = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    data = tomllib.loads(config.read_text(encoding="utf-8")) if config.is_file() else {}
    if not same_folder(data.get("marketplaces", {}).get(MARKETPLACE, {}).get("source")):
        return [f"Codex: does not use this folder; run: codex plugin marketplace add {ROOT}"], True
    lines, ok = [], True
    for plugin_id, settings in data.get("plugins", {}).items():
        name, _, marketplace = plugin_id.partition("@")
        if marketplace != MARKETPLACE or not settings.get("enabled", True):
            continue
        manifest = ROOT / "plugins" / name / ".codex-plugin" / "plugin.json"
        if not manifest.is_file():
            lines.append(f"Codex: {name} is installed but no longer in this repository")
            continue
        try:
            done = subprocess.run(
                ["codex", "plugin", "add", plugin_id],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=60,
            )
            error = (done.stderr.strip() or done.stdout.strip() or "failed") if done.returncode else ""
        except (OSError, subprocess.TimeoutExpired) as exc:
            error = str(exc)
        if error:
            ok = False
            lines.append(f"Codex: {name} was not refreshed: {error}")
        else:
            lines.append(f"Codex: {name} {json.loads(manifest.read_text(encoding='utf-8'))['version']}")
    return lines or ["Codex: no plugins installed from this folder"], ok


def outdated_servers(processes: str) -> list[str]:
    """Name the servers that open sessions still run at a version the plugins no longer pin."""
    lines = []
    for config in sorted(ROOT.glob("plugins/*/.mcp.codex.json")):
        for package, pinned in re.findall(
            r"(unifi-[a-z]+-mcp)(?:\[[a-z]+\])?==([\w.]+)", config.read_text(encoding="utf-8")
        ):
            running = set(re.findall(rf"{package}(?:\[[a-z]+\])?==([\w.]+)", processes)) - {pinned}
            if running:
                lines.append(
                    f"Restart open sessions: {package} {', '.join(sorted(running))} still running, {pinned} is current"
                )
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hook", action="store_true", help="refresh only, as the post-merge hook")
    hook = parser.parse_args().hook
    branch = git("branch", "--show-current")
    if branch != "main":
        if hook:
            return 0
        raise SystemExit(f"This checkout is on {branch or 'a detached commit'}. Dogfooding follows main; switch first.")
    if not hook:
        # The refresh below covers this pull, so the hook would only repeat it.
        git("-c", f"core.hooksPath={os.devnull}", "pull", "--ff-only", "--quiet", "origin", "main")
        print(install_hook())
    codex, ok = refresh_codex()
    processes = subprocess.run(["ps", "-axo", "command"], capture_output=True, text=True).stdout
    print("\n".join([claude_status(), *codex, *outdated_servers(processes)]))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
