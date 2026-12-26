"""Offline checks for user-facing links on GitHub, GitHub Pages and PyPI."""

import re
import tomllib
import unittest
from functools import cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
SITE = ROOT / "docs"
REPO = "/sirkirby/unifi-mcp/"
LINK = re.compile(r"""\]\(([^\s)]+)\)|(?:href|src)=["']([^"']+)["']""")
CODE_BLOCK = re.compile(r"^```.*?^```[^\n]*", re.MULTILINE | re.DOTALL)


@cache
def anchors(path: Path) -> set[str]:
    content = CODE_BLOCK.sub("", path.read_text(encoding="utf-8"))
    result = set(re.findall(r"""\bid=["']([^"']+)["']""", content))
    if path.suffix == ".md":
        for title in re.findall(r"^#+ +(.+)$", content, re.MULTILINE):
            title = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", title)
            result.add(re.sub(r"[^\w -]", "", title.strip().lower()).replace(" ", "-"))
    return result


def destination(source: Path, href: str) -> Path | None:
    url = urlsplit(href)
    path = unquote(url.path)
    if url.hostname == "raw.githubusercontent.com" and path.startswith(REPO + "main/"):
        return ROOT / path.removeprefix(REPO + "main/")
    if url.hostname == "github.com" and path.startswith(REPO):
        for ref in ("tree/main/", "blob/main/"):
            if path.startswith(REPO + ref):
                return ROOT / path.removeprefix(REPO + ref)
        return None  # Issues, releases and other GitHub services.
    if url.hostname == "unifimcp.com":
        return SITE / path.lstrip("/")
    if url.scheme or url.netloc:
        return None
    if path.startswith("/"):
        return (SITE if source.suffix == ".html" else ROOT) / path.lstrip("/")
    return source.parent / path if path else source


class DocumentationLinks(unittest.TestCase):
    def test_local_paths_and_anchors(self):
        paths = set()
        for pattern in (
            "*.md",
            "docs/*.md",
            "docs/*.html",
            "docs/sponsor/index.html",
            "apps/*/README.md",
            "apps/*/docs/*.md",
            "packages/*/README.md",
            "examples/**/*.md",
            "plugins/*/README.md",
            "plugins/*/skills/*/SKILL.md",
        ):
            paths.update(ROOT.glob(pattern))
        self.assertIn(ROOT / "README.md", paths)
        self.assertIn(SITE / "index.html", paths)
        for path in sorted(paths):
            text = CODE_BLOCK.sub("", path.read_text(encoding="utf-8"))
            if path.suffix == ".md":
                text = re.sub(r"`[^`\n]*`", "", text)
            for markdown, html in LINK.findall(text):
                href = markdown or html
                target = destination(path, href)
                if target is None:
                    continue
                with self.subTest(source=str(path.relative_to(ROOT)), link=href):
                    target = target.resolve()
                    self.assertTrue(target.is_relative_to(ROOT))
                    self.assertTrue(target.exists(), f"Missing {target}")
                    if target.is_dir():
                        target /= (
                            "index.html"
                            if target.is_relative_to(SITE) and (target / "index.html").exists()
                            else "README.md"
                        )
                    fragment = unquote(urlsplit(href).fragment)
                    if fragment and target.suffix in {".html", ".md"}:
                        self.assertIn(fragment, anchors(target))

    def test_package_links_resolve_off_github(self):
        packages = list(ROOT.glob("apps/*/pyproject.toml")) + list(ROOT.glob("packages/*/pyproject.toml"))
        checked = set()
        for path in packages:
            project = tomllib.loads(path.read_text())["project"]
            if "readme" not in project or "Private :: Do Not Upload" in project.get("classifiers", []):
                continue
            checked.add(project["name"])
            text = (path.parent / project["readme"]).read_text()
            for link, src in LINK.findall(CODE_BLOCK.sub("", text)):
                with self.subTest(package=project["name"], url=link or src):
                    self.assertIn(urlsplit(link or src).scheme, {"https", "mailto"})
        self.assertTrue({"unifi-network-mcp", "unifi-api-server", "unifi-mcp-relay"} <= checked)
