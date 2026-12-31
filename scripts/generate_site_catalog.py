"""Generate the static site header, footer, community metrics, tool explorer and operation counts."""

from __future__ import annotations

import argparse
import ast
import json
import re
from datetime import datetime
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


def render_layout(page: Path, html: str, components: dict[str, str]) -> str:
    for name, component in components.items():
        start = f"<!-- BEGIN generated {name} -->"
        end = f"<!-- END generated {name} -->"
        if html.count(start) != 1 or html.count(end) != 1 or html.index(start) >= html.index(end):
            raise ValueError(f"Expected one {name} block in {page}")
        html = html.partition(start)[0] + start + "\n" + component + end + html.partition(end)[2]
    return html


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    homepage = ROOT / "docs/index.html"
    catalog = ROOT / "docs/data/tools.json"
    readme = ROOT / "README.md"
    html, markdown, data = render(homepage.read_text(encoding="utf-8"), readme.read_text(encoding="utf-8"))
    templates = ROOT / "scripts/site"
    stats = json.loads((ROOT / "docs/data/project-stats.json").read_text(encoding="utf-8"))
    stars = stats["github"]["stars"]
    timestamp = datetime.fromisoformat(stats["generated_at"])
    metrics_template = (templates / "metrics.html").read_text(encoding="utf-8")
    metrics = metrics_template.format(
        timestamp=timestamp.isoformat().replace("+00:00", "Z"),
        updated=f"{timestamp:%b} {timestamp.day}, {timestamp:%Y · %H:%M UTC}",
        python=stats["python"]["total"],
        packages=len(stats["python"]["packages"]),
        containers=stats["containers"]["total"],
        images=len(stats["containers"]["packages"]),
        merged=stats["community"]["merged_pull_requests"],
        people=stats["community"]["contributors"],
    )
    html = render_layout(homepage, html, {"metrics": metrics})
    components = {
        "header": (templates / "header.html").read_text(encoding="utf-8").replace("{{stars}}", f"{stars:,}"),
        "footer": (templates / "footer.html").read_text(encoding="utf-8"),
    }
    outputs = {catalog: data, readme: markdown}
    for name in ("index.html", "sponsor/index.html", "privacy.html", "404.html"):
        page = ROOT / "docs" / name
        source = html if page == homepage else page.read_text(encoding="utf-8")
        outputs[page] = render_layout(page, source, components)

    for path, content in outputs.items():
        if path.is_file() and path.read_text(encoding="utf-8") == content:
            continue
        if args.check:
            print(f"{path.relative_to(ROOT)} is out of date. Run make site-catalog.")
            return 1
        path.write_text(content, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
