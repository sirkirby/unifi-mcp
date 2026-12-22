"""Plugin tool counts and generated references follow the server release the plugin pins.

Credential-free Git fixtures: a release tag carries one tool manifest and the
workspace manifest has one more tool, as on a server PR that adds a tool. The
pinned manifest is read with ``git show <tag>:<manifest>`` from local tags.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(ROOT / "scripts"))
refs = _load("plugin_tool_refs", ROOT / "scripts/plugin_tool_refs.py")
generator = _load("generate_skill_references", ROOT / "scripts/generate_skill_references.py")
site = _load("docs_test_site_content", ROOT / "tests/docs/test_site_content.py")
git = refs.git

MANIFEST = "apps/network/src/unifi_network_mcp/tools_manifest.json"
REFERENCE = "plugins/unifi-network/skills/unifi-network/references/network-tools.md"
SKILL = "plugins/unifi-network/skills/unifi-network/SKILL.md"
RELEASED = ("unifi_list_clients", "unifi_get_client_details")
ADDED = "unifi_get_incident_evidence"


def write(root: Path, path: str, text: str) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def manifest(root: Path, *tools: str) -> None:
    write(
        root,
        MANIFEST,
        json.dumps(
            {
                "count": len(tools),
                "module_map": {name: "unifi_network_mcp.tools.clients" for name in tools},
                "tools": [
                    {"name": name, "description": f"Fixture tool {name}.", "schema": {"input": {"properties": {}}}}
                    for name in tools
                ],
            }
        ),
    )


def pin(root: Path, version: str) -> None:
    server = {"unifi-network": {"command": "uvx", "args": [f"unifi-network-mcp=={version}"]}}
    write(root, "plugins/unifi-network/.mcp.codex.json", json.dumps({"mcpServers": server}))
    write(
        root, "plugins/unifi-network/.claude-plugin/plugin.json", json.dumps({"version": "1.0.0", "mcpServers": server})
    )


def release(root: Path, tag: str) -> None:
    git(root, "add", ".")
    git(root, "commit", "-qm", tag)
    git(root, "tag", tag)


def skill_states(root: Path, count: int) -> None:
    write(root, SKILL, f"It provides {count} tools covering clients.\n")


def plugin_count_matches(root: Path) -> bool:
    """The plugin count surface check, against the release the plugin pins."""
    return site.states_count((root / SKILL).read_text(encoding="utf-8"), refs.pinned_tool_count(root, "network"))


def reference_tools(root: Path) -> str:
    return (root / REFERENCE).read_text(encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    # Fixture identity and hooks are scoped to this disposable repository.
    git(tmp_path, "config", "--local", "user.name", "Fixture")
    git(tmp_path, "config", "--local", "user.email", "fixture@example.invalid")
    git(tmp_path, "config", "--local", "commit.gpgsign", "false")
    git(tmp_path, "config", "--local", "core.hooksPath", str(tmp_path / "no-hooks"))
    pin(tmp_path, "0.37.0")
    manifest(tmp_path, *RELEASED)
    write(
        tmp_path,
        REFERENCE,
        "# Network Server Tool Reference (0 tools)\n\n## Clients\n\n"
        "<!-- AUTO:tools:clients -->\n<!-- /AUTO:tools:clients -->\n",
    )
    skill_states(tmp_path, len(RELEASED))
    release(tmp_path, "network/v0.37.0")
    generator.run(tmp_path, check_mode=False)
    git(tmp_path, "commit", "-qam", "generated references")
    # A server change adds a tool to the workspace manifest; nothing is tagged yet.
    manifest(tmp_path, *RELEASED, ADDED)
    return tmp_path


def test_a_workspace_tool_leaves_plugin_references_and_counts_on_the_pinned_release(repo: Path) -> None:
    assert generator.run(repo, check_mode=True) == 0
    assert generator.run(repo, check_mode=False) == 0
    text = reference_tools(repo)
    assert "(2 tools)" in text and ADDED not in text
    assert all(f"`{name}`" in text for name in RELEASED)
    assert plugin_count_matches(repo)


def test_plugin_text_stating_the_workspace_count_fails(repo: Path) -> None:
    skill_states(repo, len(RELEASED) + 1)
    assert not plugin_count_matches(repo)


def test_moving_the_pin_requires_the_new_count_and_references(repo: Path) -> None:
    release(repo, "network/v0.38.0")
    pin(repo, "0.38.0")
    # The plugin release moves the pin: the old references and count no longer pass.
    assert generator.run(repo, check_mode=True) == 1
    assert not plugin_count_matches(repo)

    # Generation brings the references and the skill's count to the new pin.
    assert generator.run(repo, check_mode=False) == 0
    assert generator.run(repo, check_mode=True) == 0
    assert "(3 tools)" in reference_tools(repo) and f"`{ADDED}`" in reference_tools(repo)
    assert "It provides 3 tools" in (repo / SKILL).read_text(encoding="utf-8")
    assert plugin_count_matches(repo)


def test_the_release_writeback_moves_references_and_counts_with_the_pin(repo: Path, monkeypatch) -> None:
    versions = _load("plugin_versions", ROOT / "scripts/plugin_versions.py")
    # The version guard needs marketplaces; tests/test_plugin_versions.py covers it.
    monkeypatch.setattr(versions, "check", lambda *args: None)
    release(repo, "network/v0.38.0")
    # The writeback's real server.json generator, invoked by the module as in CI.
    write(repo, "scripts/generate_server_manifest.py", (ROOT / "scripts/generate_server_manifest.py").read_text())
    versions.sync(repo)
    assert versions.plugin_state(repo / "plugins/unifi-network")[1] == {"unifi-network-mcp": "0.38.0"}
    assert generator.run(repo, check_mode=True) == 0
    assert f"`{ADDED}`" in reference_tools(repo)
    assert plugin_count_matches(repo)


def test_a_missing_pinned_tag_is_reported_not_replaced_by_the_workspace(repo: Path) -> None:
    pin(repo, "0.39.0")
    with pytest.raises(ValueError, match=r"pinned release tag network/v0\.39\.0 is missing; fetch tags"):
        generator.run(repo, check_mode=True)


def _sitemanager_pin_tag() -> str:
    """The release tag the shipped bundle pins, which moves with every server release."""
    args = json.loads((ROOT / "plugins/unifi-sitemanager/.mcp.codex.json").read_text())["mcpServers"][
        "unifi-sitemanager"
    ]["args"]
    return "sitemanager/v" + args[-1].removeprefix("unifi-sitemanager-mcp==")


# A pinned release lists one of these: the dispatchers by effect, or the ones before them.
META_SURFACES = (
    {"tool_index", "read", "change", "disrupt", "load_tools"},
    {"tool_index", "read", "load_tools"},
    {"tool_index", "execute", "batch", "batch_status", "batch_cancel", "load_tools"},
)


def meta_surface(names: set[str], prefix: str) -> set[str]:
    return {name.removeprefix(f"{prefix}_") for name in names}


SITEMANAGER_TAG = _sitemanager_pin_tag()


@pytest.fixture
def sitemanager_repo(tmp_path: Path) -> Path:
    """A tagged first cloud release, with workspace-only drift after the tag."""
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "--local", "user.name", "Fixture")
    git(tmp_path, "config", "--local", "user.email", "fixture@example.invalid")
    git(tmp_path, "config", "--local", "commit.gpgsign", "false")
    git(tmp_path, "config", "--local", "core.hooksPath", str(tmp_path / "no-hooks"))
    bundle = "plugins/unifi-sitemanager"
    for filename in (
        ".mcp.codex.json",
        ".claude-plugin/plugin.json",
        ".codex-plugin/plugin.json",
        "skills/unifi-sitemanager/SKILL.md",
        "skills/unifi-sitemanager/references/sitemanager-tools.md",
    ):
        write(tmp_path, f"{bundle}/{filename}", (ROOT / bundle / filename).read_text())
    path = "apps/sitemanager/src/unifi_sitemanager_mcp/tools_manifest.json"
    source = json.loads((ROOT / path).read_text())
    write(tmp_path, path, json.dumps(source))
    release(tmp_path, SITEMANAGER_TAG)
    source["tools"].append({"name": "sitemanager_fixture_future", "schema": {"input": {"properties": {}}}})
    write(tmp_path, path, json.dumps(source))
    return tmp_path


def test_sitemanager_pinned_surface_has_nine_domain_tools_and_its_meta_tools(sitemanager_repo: Path) -> None:
    tag, pinned = refs.pinned_manifest(sitemanager_repo, "sitemanager")
    assert tag == SITEMANAGER_TAG
    domain = set(pinned["module_map"])
    names = {tool["name"] for tool in pinned["tools"]}
    assert len(domain) == 9
    assert meta_surface(names - domain, "sitemanager") in META_SURFACES
    assert "sitemanager_get_support_bundle" not in names
    assert "sitemanager_fixture_future" not in names
    for tool in pinned["tools"]:
        if tool["name"] in domain:
            assert tool["annotations"]["readOnlyHint"] is True
    assert "sitemanager_get_support_bundle" not in refs.pinned_release(sitemanager_repo, "sitemanager").tools


def test_sitemanager_reference_generator_handles_multiword_title(sitemanager_repo: Path) -> None:
    reference = "plugins/unifi-sitemanager/skills/unifi-sitemanager/references/sitemanager-tools.md"
    original = (sitemanager_repo / reference).read_text()
    # Whatever counts the committed header holds, make them wrong.
    drifted = re.sub(
        r"\(\d+ read-only domain tools, plus \d+ meta-tools\)",
        "(0 read-only domain tools, plus 6 meta-tools)",
        original,
    )
    assert drifted != original
    write(sitemanager_repo, reference, drifted)
    assert generator.run(sitemanager_repo, check_mode=True) == 1
    assert generator.run(sitemanager_repo, check_mode=False) == 0
    text = (sitemanager_repo / reference).read_text()
    assert "# Site Manager Server Tool Reference (9 read-only domain tools, plus 3 meta-tools)" in text
    assert "sitemanager_fixture_future" not in text
    assert generator.run(sitemanager_repo, check_mode=True) == 0


def test_sitemanager_missing_release_tag_never_uses_workspace(sitemanager_repo: Path) -> None:
    git(sitemanager_repo, "tag", "-d", SITEMANAGER_TAG)
    with pytest.raises(ValueError, match=f"pinned release tag {re.escape(SITEMANAGER_TAG)} is missing; fetch tags"):
        refs.pinned_manifest(sitemanager_repo, "sitemanager")


DRIVE_BUNDLE = "plugins/unifi-drive"
DRIVE_REFERENCE = f"{DRIVE_BUNDLE}/skills/unifi-drive/references/drive-tools.md"
DRIVE_SKILL = f"{DRIVE_BUNDLE}/skills/unifi-drive/SKILL.md"


def _drive_pin_tag() -> str:
    args = json.loads((ROOT / DRIVE_BUNDLE / ".mcp.codex.json").read_text())["mcpServers"]["unifi-drive"]["args"]
    return "drive/v" + args[-1].removeprefix("unifi-drive-mcp==")


@pytest.fixture
def drive_repo(tmp_path: Path) -> Path:
    """The shipped Drive bundle and its pinned release, with workspace-only drift after the tag."""
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "--local", "user.name", "Fixture")
    git(tmp_path, "config", "--local", "user.email", "fixture@example.invalid")
    git(tmp_path, "config", "--local", "commit.gpgsign", "false")
    git(tmp_path, "config", "--local", "core.hooksPath", str(tmp_path / "no-hooks"))
    for filename in (".mcp.codex.json", ".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
        write(tmp_path, f"{DRIVE_BUNDLE}/{filename}", (ROOT / DRIVE_BUNDLE / filename).read_text())
    for path in (DRIVE_SKILL, DRIVE_REFERENCE):
        write(tmp_path, path, (ROOT / path).read_text())
    tag = _drive_pin_tag()
    path = refs.manifest_path("drive")
    source = json.loads(git(ROOT, "show", f"{tag}:{path}"))
    write(tmp_path, path, json.dumps(source))
    release(tmp_path, tag)
    source["tools"].append({"name": "drive_fixture_future", "schema": {"input": {"properties": {"confirm": {}}}}})
    source["module_map"]["drive_fixture_future"] = "unifi_drive_mcp.tools.nfs"
    write(tmp_path, path, json.dumps(source))
    return tmp_path


def test_drive_counts_domain_tools_and_meta_tools_from_its_pin(drive_repo: Path) -> None:
    tag, pinned = refs.pinned_manifest(drive_repo, "drive")
    assert tag == _drive_pin_tag()
    domain = set(pinned["module_map"])
    names = {tool["name"] for tool in pinned["tools"]}
    assert refs.tool_count(pinned, "drive") == len(domain) > 0
    assert meta_surface(names - domain, "drive") in META_SURFACES
    assert "drive_fixture_future" not in names
    assert "drive_get_support_bundle" not in refs.pinned_release(drive_repo, "drive").tools


def test_drive_reference_and_skill_counts_name_domain_tools_without_read_only(drive_repo: Path) -> None:
    for path in (DRIVE_REFERENCE, DRIVE_SKILL):
        original = (drive_repo / path).read_text()
        drifted = re.sub(r"\d+ domain tools, plus \d+ meta-tools", "0 domain tools, plus 6 meta-tools", original)
        assert drifted != original
        write(drive_repo, path, drifted)
    assert generator.run(drive_repo, check_mode=True) == 1
    assert generator.run(drive_repo, check_mode=False) == 0
    # The counts come from the pinned release's manifest, not a number fixed here.
    pinned = refs.pinned_manifest(drive_repo, "drive")[1]
    count = refs.tool_count(pinned, "drive")
    meta = len(pinned["tools"]) - count
    reference = (drive_repo / DRIVE_REFERENCE).read_text()
    assert f"# Drive Server Tool Reference ({count} domain tools, plus {meta} meta-tools)" in reference
    assert "drive_fixture_future" not in reference
    assert "| `drive_set_file_service` | Mutate |" in reference
    assert f"It provides {count} domain tools, plus {meta} meta-tools." in (drive_repo / DRIVE_SKILL).read_text()
    assert generator.run(drive_repo, check_mode=True) == 0


def _innerspace_pin_tag() -> str:
    """The release tag the shipped InnerSpace bundle pins."""
    args = json.loads((ROOT / "plugins/unifi-innerspace/.mcp.codex.json").read_text())["mcpServers"][
        "unifi-innerspace"
    ]["args"]
    return "innerspace/v" + args[-1].removeprefix("unifi-innerspace-mcp==")


INNERSPACE_TAG = _innerspace_pin_tag()
INNERSPACE_MANIFEST = "apps/innerspace/src/unifi_innerspace_mcp/tools_manifest.json"
INNERSPACE_REFERENCE = "plugins/unifi-innerspace/skills/unifi-innerspace/references/innerspace-tools.md"


@pytest.fixture
def innerspace_repo(tmp_path: Path) -> Path:
    """The shipped bundle and the pinned tag's manifest under that tag, with workspace-only drift after it."""
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "--local", "user.name", "Fixture")
    git(tmp_path, "config", "--local", "user.email", "fixture@example.invalid")
    git(tmp_path, "config", "--local", "commit.gpgsign", "false")
    git(tmp_path, "config", "--local", "core.hooksPath", str(tmp_path / "no-hooks"))
    bundle = "plugins/unifi-innerspace"
    for filename in (
        ".mcp.codex.json",
        ".claude-plugin/plugin.json",
        ".codex-plugin/plugin.json",
        "skills/unifi-innerspace/SKILL.md",
        "skills/unifi-innerspace/references/innerspace-tools.md",
    ):
        write(tmp_path, f"{bundle}/{filename}", (ROOT / bundle / filename).read_text())
    source = json.loads(git(ROOT, "show", f"{INNERSPACE_TAG}:{INNERSPACE_MANIFEST}"))
    write(tmp_path, INNERSPACE_MANIFEST, json.dumps(source))
    release(tmp_path, INNERSPACE_TAG)
    source["tools"].append({"name": "innerspace_fixture_future", "schema": {"input": {"properties": {}}}})
    write(tmp_path, INNERSPACE_MANIFEST, json.dumps(source))
    return tmp_path


def test_innerspace_pinned_surface_counts_domain_and_meta_tools(innerspace_repo: Path) -> None:
    tag, pinned = refs.pinned_manifest(innerspace_repo, "innerspace")
    assert tag == INNERSPACE_TAG
    domain = set(pinned["module_map"])
    names = {tool["name"] for tool in pinned["tools"]}
    meta = names - domain
    assert meta_surface(meta, "innerspace") in META_SURFACES
    assert "innerspace_fixture_future" not in names
    assert refs.pinned_tool_count(innerspace_repo, "innerspace") == len(domain)


def test_innerspace_shipped_reference_and_skill_match_the_pinned_release(innerspace_repo: Path) -> None:
    # The shipped files are already generated from the release the bundle pins.
    assert generator.run(innerspace_repo, check_mode=True) == 0
    pinned = refs.pinned_manifest(innerspace_repo, "innerspace")[1]
    domain = len(pinned["module_map"])
    phrase = f"{domain} domain tools, plus {len(pinned['tools']) - domain} meta-tools"
    text = (innerspace_repo / INNERSPACE_REFERENCE).read_text()
    assert text.startswith(f"# InnerSpace Server Tool Reference ({phrase})\n")
    assert "innerspace_fixture_future" not in text
    skill = innerspace_repo / "plugins/unifi-innerspace/skills/unifi-innerspace/SKILL.md"
    assert f"It provides {phrase}." in skill.read_text()


def test_innerspace_reference_generator_restores_a_drifted_count(innerspace_repo: Path) -> None:
    path = innerspace_repo / INNERSPACE_REFERENCE
    original = path.read_text()
    path.write_text(re.sub(r"\(\d+ domain tools, plus \d+ meta-tools\)", "(0 tools)", original, count=1))
    assert generator.run(innerspace_repo, check_mode=True) == 1
    assert generator.run(innerspace_repo, check_mode=False) == 0
    assert path.read_text() == original


def test_innerspace_missing_release_tag_never_uses_workspace(innerspace_repo: Path) -> None:
    git(innerspace_repo, "tag", "-d", INNERSPACE_TAG)
    with pytest.raises(ValueError, match=f"pinned release tag {re.escape(INNERSPACE_TAG)} is missing; fetch tags"):
        refs.pinned_manifest(innerspace_repo, "innerspace")
