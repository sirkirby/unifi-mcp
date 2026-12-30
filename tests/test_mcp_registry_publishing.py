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


def _values(node: object) -> list[object]:
    if node and isinstance(node, dict):
        return [value for child in node.values() for value in _values(child)]
    if node and isinstance(node, list):
        return [value for child in node for value in _values(child)]
    return [node]


def test_empty_containers_count_as_values() -> None:
    assert _values({"a": [{"choices": [], "b": {}}, 1]}) == [[], {}, 1]


@pytest.mark.parametrize("app", APPS)
def test_a_repeated_publish_sends_what_the_registry_stored(app: str) -> None:
    # The registry leaves out false and empty values, then compares a repeat with what it stored.
    assert [value for value in _values(_mod.build_server_manifest(app, "1.2.3")) if not value] == []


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


MESSAGE = "Has a known flaw. Please upgrade to 0.64.1 or later."


def _entry(status: str, message: str | None = None) -> str:
    return json.dumps(
        {"_meta": {"io.modelcontextprotocol.registry/official": {"status": status, "statusMessage": message}}}
    )


def _deprecate(
    tmp_path: Path,
    old: str,
    reason: str = "Has a known flaw.",
    before: str = _entry("active"),
    after: str = _entry("deprecated", MESSAGE),
) -> tuple[int, str]:
    """Run the step against a stand-in registry; return the exit code and the publisher's arguments."""
    calls, listed, updated = tmp_path / "calls", tmp_path / "listed", tmp_path / "updated"
    calls.touch()
    listed.write_text(before)
    updated.write_text(after)
    (tmp_path / "mcp-publisher").write_text(f'#!/bin/bash\nprintf "%s|" "$@" >> "{calls}"\ncp "{updated}" "{listed}"\n')
    (tmp_path / "curl").write_text(f'#!/bin/bash\ncp "{listed}" "$RUNNER_TEMP/old.json"\n')
    for name in ("mcp-publisher", "curl"):
        (tmp_path / name).chmod(0o755)
    run = subprocess.run(
        ["bash", "-e", "-c", _step("Deprecate an older version")["run"]],
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(tmp_path),
            "REGISTRY_URL": "https://registry.invalid",
            "APP": "network",
            "VERSION": "0.64.1",
            "OLD": old,
            "REASON": reason,
        },
        capture_output=True,
        text=True,
    )
    return run.returncode, calls.read_text()


UPDATE = f"status|--status|deprecated|--message|{MESSAGE}|io.github.sirkirby/unifi-network-mcp|0.7.8|"


@pytest.mark.parametrize("before", [_entry("active"), _entry("deprecated", "An older reason.")])
def test_a_manual_run_deprecates_one_older_version_and_names_the_upgrade(before: str, tmp_path: Path) -> None:
    assert _deprecate(tmp_path, "0.7.8", before=before) == (0, UPDATE)


def test_a_rerun_skips_the_update_the_registry_would_refuse(tmp_path: Path) -> None:
    assert _deprecate(tmp_path, "0.7.8", before=_entry("deprecated", MESSAGE)) == (0, "")


def test_an_update_that_does_not_show_publicly_fails_the_run(tmp_path: Path) -> None:
    code, args = _deprecate(tmp_path, "0.7.8", after=_entry("active"))

    assert code != 0
    assert args == UPDATE


@pytest.mark.parametrize(
    ("old", "reason"),
    [
        ("0.64.1", "Why."),
        ("0.64.10", "Why."),
        ("1.0.0", "Why."),
        ("0.7", "Why."),
        ("--all-versions", "Why."),
        ("0.7.8", ""),
    ],
)
def test_the_current_version_and_bad_input_are_never_deprecated(old: str, reason: str, tmp_path: Path) -> None:
    code, args = _deprecate(tmp_path, old, reason)

    assert code != 0
    assert args == ""


def test_a_release_never_deprecates_anything_by_itself() -> None:
    triggers = _workflow(PUBLISH)[True]

    assert set(triggers["workflow_call"]["inputs"]) == {"tag"}
    assert _step("Deprecate an older version")["if"] == "${{ inputs.deprecate }}"
