#!/usr/bin/env python3
"""Check that tool names in shipped plugin files exist in the releases plugins pin.

Every ``unifi_``/``protect_``/``access_``/``sitemanager_``/``drive_``/``innerspace_`` name in a plugin's
files must exist in
the ``tools_manifest.json`` of the server release that the product's plugin pins,
read from that release tag in git. That is what users actually run. The same
pinned manifest (:func:`pinned_manifest`) drives the generated plugin tool
references and the plugin tool counts. Skills in the skills-only
``unifi-intelligence`` bundle may also name tools the latest released cloud
worker serves through a connected relay; the relay itself only forwards product
tools.

Uses only the standard library, like ``plugin_versions.py``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from plugin_versions import git, latest_tag, pin_tag, plugin_state

PREFIXES = {
    "unifi": "network",
    "protect": "protect",
    "access": "access",
    "sitemanager": "sitemanager",
    "drive": "drive",
    "innerspace": "innerspace",
}
TOOL_NAME = re.compile(r"(?<![\w./-])(unifi|protect|access|sitemanager|drive|innerspace)_[a-z0-9_]*[a-z0-9](?![\w-])")
# A tool named without its product prefix (``delete_firewall_rule``) matches no tool, so an agent
# cannot call it. Read in Markdown only: scripts use such names for their own functions, and the
# generated blocks of the tool references copy the pinned server's own descriptions.
BARE_TOOL_NAME = re.compile(
    r"(?<![\w./-])(?:list|get|create|update|delete|toggle|set|add|remove|rename|reboot|lock|unlock)_"
    r"[a-z0-9_]*[a-z0-9](?![\w-])"
)
# Verb-first identifiers that are fields and parameters, not tools.
NOT_BARE_TOOLS = frozenset({"create_allow_respond", "remove_port_idxs", "update_data", "update_available"})
GENERATED_BLOCK = re.compile(r"^<!-- (/?)AUTO:")
# Every server registers these meta-tools, whatever its manifest lists. The manifest names the dispatchers it offers.
META_TOOLS = ("tool_index", "load_tools")
# So does the shared package every server installs at its newest release, once that release has it.
VAULT_LIST = "setup_list_vault"
VAULT_LIST_SOURCE = "packages/unifi-mcp-shared/src/unifi_mcp_shared/vault_list.py"
# Prefixed identifiers that are not tools: Access event types and topics, and field names.
NOT_TOOLS = frozenset({"access_granted", "access_denied", "access_denial", "access_end", "protect_camera_id"})
WORKER_SOURCE = "apps/worker/worker/src/"
# A tool definition's name, in a TypeScript object literal or a JSON definition file.
WORKER_TOOL = re.compile(
    r'^\s*"?name"?: "((?:unifi|protect|access|sitemanager|drive|innerspace)_[a-z0-9_]+)",?$', re.MULTILINE
)


@dataclass
class Release:
    """Tool names one release serves, and where they came from."""

    source: str
    tools: set[str] = field(default_factory=set)


def tag_exists(root: Path, tag: str) -> bool:
    try:
        git(root, "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}")
    except ValueError:
        return False
    return True


def manifest_path(product: str) -> str:
    """Where a product's tool manifest lives, in the workspace and in every release tag."""
    return f"apps/{product}/src/unifi_{product}_mcp/tools_manifest.json"


def pinned_manifest(root: Path, product: str) -> tuple[str, dict]:
    """The release tag the product's plugin pins, and the tool manifest at that tag.

    Read with ``git show <tag>:<manifest>`` from local tags, so it needs no
    network access, only tags fetched (``git fetch --tags``).
    """
    bundle = root / "plugins" / f"unifi-{product}"
    if not bundle.is_dir():
        raise ValueError(f"no unifi-{product} plugin pins a {product} release")
    package = f"unifi-{product}-mcp"
    version = plugin_state(bundle)[1].get(package)
    if version is None:
        raise ValueError(f"unifi-{product}: no {package} pin")
    tag = pin_tag(package, version)
    if not tag_exists(root, tag):
        if product == "network" and tag_exists(root, f"v{version}"):
            tag = f"v{version}"
        else:
            raise ValueError(f"unifi-{product}: pinned release tag {tag} is missing; fetch tags (git fetch --tags)")
    path = manifest_path(product)
    try:
        return tag, json.loads(git(root, "show", f"{tag}:{path}"))
    except ValueError as exc:
        raise ValueError(f"unifi-{product}: release {tag} has no {path}") from exc


def tool_count(manifest: dict, product: str) -> int:
    """Site Manager, InnerSpace and Drive count domain tools; retain the other products' released totals."""
    return len(manifest["module_map"]) if product in ("sitemanager", "innerspace", "drive") else len(manifest["tools"])


def pinned_tool_count(root: Path, product: str) -> int:
    """The product's published count convention, from its pinned release."""
    return tool_count(pinned_manifest(root, product)[1], product)


def pinned_release(root: Path, product: str) -> Release:
    """Read the tool names from the release tag the product's plugin pins."""
    tag, manifest = pinned_manifest(root, product)
    tools = {tool["name"] for tool in manifest["tools"]}
    prefix = next(p for p, owner in PREFIXES.items() if owner == product)
    registered = {*META_TOOLS, VAULT_LIST} if vault_list_released(root) else META_TOOLS
    return Release(f"{tag} (pinned by unifi-{product})", tools | {f"{prefix}_{name}" for name in registered})


def vault_list_released(root: Path) -> bool:
    """Whether the newest shared release has the tool that lists a vault during setup."""
    version = latest_tag(set(git(root, "tag", "--list", "shared/v*").splitlines()), "shared")
    return version is not None and bool(git(root, "ls-tree", "--name-only", f"shared/v{version}", VAULT_LIST_SOURCE))


def worker_release(root: Path) -> Release:
    """Read the tool names the latest released cloud worker defines."""
    version = latest_tag(set(git(root, "tag", "--list", "worker/v*").splitlines()), "worker")
    if version is None:
        return Release("no released worker (no worker/v* tag; fetch tags)")
    tag = f"worker/v{version}"
    tools = set()
    for path in git(root, "ls-tree", "-r", "--name-only", tag, "--", WORKER_SOURCE).splitlines():
        if path.endswith((".ts", ".json")):
            tools.update(WORKER_TOOL.findall(git(root, "show", f"{tag}:{path}")))
    return Release(f"worker {tag}", tools)


def workspace_modules(root: Path) -> set[str]:
    """Python import names of workspace packages, which share the tool prefixes."""
    return {path.parent.name for path in root.glob("*/*/src/*/__init__.py")}


def check(root: Path) -> int:
    """Raise ValueError listing every unknown tool name; return the number of names checked."""
    releases: dict[str, Release] = {}
    worker: Release | None = None
    ignored = NOT_TOOLS | workspace_modules(root)
    errors: list[str] = []
    seen: set[tuple[str, str]] = set()
    for bundle in sorted(path for path in (root / "plugins").iterdir() if path.is_dir()):
        for path in sorted(p for p in bundle.rglob("*") if p.is_file()):
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue
            hand_written = path.suffix == ".md"
            for lineno, line in enumerate(text.splitlines(), 1):
                if marker := GENERATED_BLOCK.match(line):
                    hand_written = bool(marker[1])
                for bare in BARE_TOOL_NAME.findall(line) if hand_written else ():
                    if bare not in NOT_BARE_TOOLS:
                        where = path.relative_to(root)
                        errors.append(f"{where}:{lineno}: {bare} has no product prefix, so it names no tool")
                for match in TOOL_NAME.finditer(line):
                    name = match[0]
                    if name in ignored:
                        continue
                    seen.add((bundle.name, name))
                    product = PREFIXES[match[1]]
                    if product not in releases:
                        releases[product] = pinned_release(root, product)
                    sources = [releases[product]]
                    # Product bundles name only their servers' tools; the skills-only bundle also uses the worker's.
                    if bundle.name not in {f"unifi-{product}" for product in PREFIXES.values()}:
                        worker = worker or worker_release(root)
                        sources.append(worker)
                    if not any(name in release.tools for release in sources):
                        where = path.relative_to(root)
                        checked = " or ".join(release.source for release in sources)
                        errors.append(f"{where}:{lineno}: {name} is not a tool in {checked}")
    if errors:
        raise ValueError("unknown tool references:\n  " + "\n  ".join(errors))
    return len(seen)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    try:
        count = check(args.root)
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print(f"Plugin tool reference check failed: {exc}", file=sys.stderr)
        return 1
    print(f"Plugin tool references match pinned releases ({count} bundle/tool references)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
