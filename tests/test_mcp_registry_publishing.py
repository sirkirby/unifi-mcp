"""Every server release lists itself in the MCP Registry, with metadata the registry accepts."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
PUBLISH = "publish-mcp-registry.yml"

_spec = importlib.util.spec_from_file_location(
    "generate_server_manifest", ROOT / "scripts" / "generate_server_manifest.py"
)
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
APPS = sorted(_mod.APP_CONFIGS)


def _workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text())


def _step(name: str) -> dict:
    return next(s for s in _workflow(PUBLISH)["jobs"]["publish"]["steps"] if s.get("name") == name)


def test_every_app_with_a_server_json_is_covered() -> None:
    assert APPS == sorted(path.parent.name for path in ROOT.glob("apps/*/server.json"))


@pytest.mark.parametrize("app", APPS)
def test_a_server_release_publishes_to_the_registry_after_pypi(app: str) -> None:
    jobs = _workflow(f"release-{app}.yml")["jobs"]
    job = jobs["publish-registry"]

    assert job["uses"] == f"./.github/workflows/{PUBLISH}"
    assert job["with"] == {"tag": "${{ github.ref_name }}"}
    assert job["needs"] == "publish-pypi"
    assert job["permissions"]["id-token"] == "write"
    assert "publish-registry" not in jobs["github-release"]["needs"]


@pytest.mark.parametrize("app", APPS)
def test_the_registry_accepts_the_metadata(app: str) -> None:
    manifest = _mod.build_server_manifest(app, "1.2.3")

    # The registry refuses longer ones, and PyPI ownership is proven by the README marker.
    assert len(manifest["description"]) <= 100
    assert len(manifest["title"]) <= 100
    assert f"<!-- mcp-name: {manifest['name']} -->" in (ROOT / "apps" / app / "README.md").read_text()


@pytest.mark.parametrize("app", APPS)
def test_the_committed_manifest_is_the_generated_one(app: str) -> None:
    committed = json.loads((ROOT / "apps" / app / "server.json").read_text())

    assert committed == _mod.build_server_manifest(app, committed["version"])


def _read_tag(tag: str, tmp_path: Path) -> tuple[int, dict[str, str]]:
    output = tmp_path / "output"
    output.touch()
    run = subprocess.run(
        ["bash", "-e", "-c", _step("Read server and version from the tag")["run"]],
        env={**os.environ, "TAG": tag, "GITHUB_OUTPUT": str(output)},
        capture_output=True,
        text=True,
    )
    return run.returncode, dict(line.split("=", 1) for line in output.read_text().splitlines())


@pytest.mark.parametrize(
    ("tag", "app", "version"),
    [
        ("network/v0.64.1", "network", "0.64.1"),
        ("innerspace/v0.6.1", "innerspace", "0.6.1"),
        ("v0.14.12", "network", "0.14.12"),
    ],
)
def test_the_tag_names_the_server_and_version(tag: str, app: str, version: str, tmp_path: Path) -> None:
    assert _read_tag(tag, tmp_path) == (0, {"app": app, "version": version})


@pytest.mark.parametrize("tag", ["network/v1.0.0-rc1", "network/1.0.0", "main", "", "network/v1.0.0\nx", "../v1.0.0"])
def test_anything_but_a_final_release_tag_is_refused(tag: str, tmp_path: Path) -> None:
    code, outputs = _read_tag(tag, tmp_path)

    assert code != 0
    assert outputs == {}


def test_the_publisher_download_is_checked_before_it_runs() -> None:
    run = _step("Install mcp-publisher")["run"]

    assert run.index("sha256sum -c -") < run.index("tar xzf")
