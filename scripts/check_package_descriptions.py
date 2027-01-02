"""Build public app and relay wheels and verify the README and project links sent to PyPI."""

from __future__ import annotations

import subprocess
import tempfile
import tomllib
from email.parser import BytesParser
from email.policy import default
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]


def check_wheel(folder: Path, output: Path) -> None:
    project = tomllib.loads((folder / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    if "Private :: Do Not Upload" in project.get("classifiers", []):
        return
    name = project["name"]
    dest = output / name
    subprocess.run(["uv", "build", "--wheel", "--package", name, "--out-dir", str(dest)], cwd=ROOT, check=True)
    (wheel,) = dest.glob("*.whl")
    with ZipFile(wheel) as archive:
        (metadata,) = (file for file in archive.namelist() if file.endswith(".dist-info/METADATA"))
        message = BytesParser(policy=default).parsebytes(archive.read(metadata))
    # The documentation tests validate all URLs in the source. Require the same
    # text in the actual artifact, including HTML images and Markdown links.
    readme = (folder / "README.md").read_text(encoding="utf-8").strip()
    if not readme or message.get_payload(decode=True).decode("utf-8").strip() != readme:
        raise ValueError(f"{name}: wheel description does not match README.md")
    if message.get("Description-Content-Type") != "text/markdown":
        raise ValueError(f"{name}: wheel description is not Markdown")
    links = dict(link.split(", ", 1) for link in message.get_all("Project-URL", []))
    for key in ("Homepage", "Documentation", "Repository", "Issues"):
        if not links.get(key, "").startswith("https://") or links[key] != project["urls"][key]:
            raise ValueError(f"{name}: missing or incorrect {key} URL")
    print(f"Verified {name} description and project URLs")


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        for spec in sorted((ROOT / "apps").glob("*/pyproject.toml")):
            check_wheel(spec.parent, Path(tmp))
        check_wheel(ROOT / "packages/unifi-mcp-relay", Path(tmp))


if __name__ == "__main__":
    main()
