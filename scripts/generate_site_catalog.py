"""Generate the GitHub Pages tool explorer and its static headline counts."""

from __future__ import annotations

import argparse
import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRODUCTS = ("network", "protect", "access", "drive", "innerspace", "sitemanager")


def network_counts(source: Path, manifest: dict) -> tuple[int, int]:
    # Read the registration constants without starting an app or loading a user's configuration.
    tree = ast.parse((source / "categories.py").read_text(encoding="utf-8"))
    direct = next(
        ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "LAZY_DIRECT_TOOLS"
    )
    domain = set(manifest["module_map"])
    helpers = {tool["name"] for tool in manifest["tools"]} - domain
    if not set(direct) <= domain or "unifi_load_tools" not in helpers:
        raise ValueError("Check Network discovery assumptions against the server registration modes")
    return len(helpers.union(direct)), len(domain) + len(helpers) - 1


def render(index: str, readme: str) -> tuple[str, str, str]:
    catalog = {}
    numbers = {}
    for product in PRODUCTS:
        source = ROOT / "apps" / product / "src" / f"unifi_{product}_mcp"
        manifest = json.loads((source / "tools_manifest.json").read_text(encoding="utf-8"))
        tools = {tool["name"]: tool for tool in manifest["tools"]}
        entries = []
        for name in sorted(manifest["module_map"]):
            tool = tools[name]
            summary = tool["description"].splitlines()[0]
            if len(summary) > 250:
                summary = summary[:250].rsplit(" ", 1)[0] + "…"
            entries.append(
                {"name": name, "title": tool["title"], "action": tool["permission_action"], "summary": summary}
            )
        catalog[product] = entries
        if product == "network":
            numbers["initial"], numbers["eager"] = network_counts(source, manifest)
            numbers["network"] = len(entries)
        index, matches = re.subn(
            rf'(data-product="{product}" data-tool-count=")\d+(".*?<strong>)\d+ tools',
            rf"\g<1>{len(entries)}\g<2>{len(entries)} tools",
            index,
            flags=re.DOTALL,
        )
        if matches != 1:
            raise ValueError(f"Expected one {product} server row in docs/index.html")
        readme, matches = re.subn(
            rf"^(\| \[[^\]]+\]\(apps/{product}/\) \| [^|]+ \| )\d+(?= \|)",
            rf"\g<1>{len(entries)}",
            readme,
            flags=re.MULTILINE,
        )
        if matches != 1:
            raise ValueError(f"Expected one {product} server row in README.md")
    total = sum(map(len, catalog.values()))
    numbers["total"] = f"{total // 10 * 10}+"
    for field, number in numbers.items():
        index, matches = re.subn(rf"( data-{field}>)[0-9+]*<", rf"\g<1>{number}<", index)
        if not matches:
            raise ValueError(f"Missing data-{field} in docs/index.html")
    return index, readme, json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    homepage = ROOT / "docs/index.html"
    catalog = ROOT / "docs/data/tools.json"
    readme = ROOT / "README.md"
    html, markdown, data = render(homepage.read_text(encoding="utf-8"), readme.read_text(encoding="utf-8"))
    for path, content in ((homepage, html), (catalog, data), (readme, markdown)):
        if path.is_file() and path.read_text(encoding="utf-8") == content:
            continue
        if args.check:
            print(f"{path.name} is out of date. Run make site-catalog.")
            return 1
        path.write_text(content, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
