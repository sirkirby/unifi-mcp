"""Tests for path-scoped release note generation."""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

_script_path = Path(__file__).parent.parent / "scripts" / "generate_release_notes.py"
_spec = importlib.util.spec_from_file_location("generate_release_notes", _script_path)
_mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _mod
_spec.loader.exec_module(_mod)

APP_CONFIGS = _mod.APP_CONFIGS
PLUGIN_SYNC_SUBJECT = _mod.PLUGIN_SYNC_SUBJECT
ClassifiedCommit = _mod.ClassifiedCommit
CommitInfo = _mod.CommitInfo
ReleaseTag = _mod.ReleaseTag
classify_commit = _mod.classify_commit
classify_commits = _mod.classify_commits
parse_release_tag = _mod.parse_release_tag
render_release_notes = _mod.render_release_notes
subject_with_links = _mod.subject_with_links


class TestParseReleaseTag:
    def test_prefixed_tag(self):
        tag = parse_release_tag("relay/v0.1.3")

        assert tag.package_key == "relay"
        assert tag.version == "0.1.3"

    def test_worker_tag(self):
        tag = parse_release_tag("worker/v1.3.1")

        assert tag.package_key == "worker"
        assert tag.version == "1.3.1"

    def test_legacy_plain_tag_maps_to_network(self):
        tag = parse_release_tag("v0.7.0")

        assert tag.package_key == "network"
        assert tag.version == "0.7.0"

    def test_rejects_unknown_prefix(self):
        with pytest.raises(ValueError, match="Unsupported release tag"):
            parse_release_tag("docs/v1.0.0")


class TestClassifyCommit:
    def test_relay_commit_matches_relay_group(self):
        commit = CommitInfo(
            sha="abc123",
            subject="fix(relay): handle reconnects",
            files=("packages/unifi-mcp-relay/src/unifi_mcp_relay/client.py",),
        )

        classified = classify_commit(commit, APP_CONFIGS["relay"])

        assert classified is not None
        assert classified.group_title == "Relay"

    def test_network_commit_does_not_match_relay(self):
        commit = CommitInfo(
            sha="abc123",
            subject="fix(network): update firewall",
            files=("apps/network/src/unifi_network_mcp/tools/firewall.py",),
        )

        assert classify_commit(commit, APP_CONFIGS["relay"]) is None

    def test_shared_commit_matches_relay_shared_group(self):
        commit = CommitInfo(
            sha="abc123",
            subject="feat(tool-index): add filtering (#145)",
            files=("packages/unifi-mcp-shared/src/unifi_mcp_shared/tool_index.py",),
        )

        classified = classify_commit(commit, APP_CONFIGS["relay"])

        assert classified is not None
        assert classified.group_title == "Shared Library"

    def test_other_product_commit_with_shared_file_does_not_match_relay(self):
        commit = CommitInfo(
            sha="abc123",
            subject="fix(network): firewall validator",
            files=(
                "apps/network/src/unifi_network_mcp/tools/firewall.py",
                "packages/unifi-mcp-shared/src/unifi_mcp_shared/validators.py",
            ),
        )

        assert classify_commit(commit, APP_CONFIGS["relay"]) is None

    def test_global_lockfile_only_commit_with_other_product_subject_is_omitted(self):
        commit = CommitInfo(
            sha="abc123",
            subject="chore(security): package security updates for protect mcp server",
            files=("uv.lock",),
        )

        assert classify_commit(commit, APP_CONFIGS["relay"]) is None

    def test_plugin_sync_commit_is_omitted_even_when_path_matches(self):
        commit = CommitInfo(
            sha="abc123",
            subject=PLUGIN_SYNC_SUBJECT,
            files=("plugins/unifi-network/.claude-plugin/plugin.json",),
        )

        assert classify_commit(commit, APP_CONFIGS["network"]) is None

    def test_worker_commit_matches_worker_group(self):
        commit = CommitInfo(
            sha="abc123",
            subject="fix(worker): preserve tool titles",
            files=("apps/worker/worker/src/relay-object.ts",),
        )

        classified = classify_commit(commit, APP_CONFIGS["worker"])

        assert classified is not None
        assert classified.group_title == "Worker"

    def test_worker_commit_does_not_match_relay(self):
        commit = CommitInfo(
            sha="abc123",
            subject="fix(worker): preserve tool titles",
            files=("apps/worker/worker/src/relay-object.ts",),
        )

        assert classify_commit(commit, APP_CONFIGS["relay"]) is None


class TestClassifyCommits:
    def test_splits_relevant_and_omitted(self):
        commits = [
            CommitInfo(
                sha="rel123",
                subject="fix(relay): reconnect cleanly",
                files=("packages/unifi-mcp-relay/src/unifi_mcp_relay/client.py",),
            ),
            CommitInfo(
                sha="net123",
                subject="fix(network): firewall",
                files=("apps/network/src/unifi_network_mcp/tools/firewall.py",),
            ),
        ]

        relevant, omitted = classify_commits(commits, APP_CONFIGS["relay"])

        assert [item.commit.sha for item in relevant] == ["rel123"]
        assert [commit.sha for commit in omitted] == ["net123"]


class TestRendering:
    def test_subject_links_pr_references(self):
        subject = subject_with_links("fix(network): firewall (#153)")

        assert "[#153](https://github.com/sirkirby/unifi-mcp/pull/153)" in subject

    def test_render_groups_changes_and_omitted_count(self):
        config = APP_CONFIGS["relay"]
        release_tag = ReleaseTag(tag="relay/v0.1.3", package_key="relay", version="0.1.3")
        relevant = [
            ClassifiedCommit(
                commit=CommitInfo(
                    sha="rel123456789",
                    subject="fix(relay): reconnect cleanly (#10)",
                    files=("packages/unifi-mcp-relay/src/unifi_mcp_relay/client.py",),
                ),
                group_title="Relay",
            )
        ]
        omitted = [
            CommitInfo(
                sha="net123",
                subject="fix(network): firewall",
                files=("apps/network/src/unifi_network_mcp/tools/firewall.py",),
            )
        ]

        notes = render_release_notes(release_tag, config, "relay/v0.1.2", relevant, omitted)

        assert "pip install unifi-mcp-relay==0.1.3" in notes
        assert "### Relay" in notes
        assert "fix(relay): reconnect cleanly" in notes
        assert "Omitted 1 unrelated monorepo commit" in notes
        assert "compare/relay/v0.1.2...relay/v0.1.3" in notes

    def test_render_no_relevant_changes(self):
        config = APP_CONFIGS["core"]
        release_tag = ReleaseTag(tag="core/v0.1.0", package_key="core", version="0.1.0")

        notes = render_release_notes(release_tag, config, None, [], [])

        assert "No package-scoped code changes were detected" in notes
        assert "commits/core/v0.1.0" in notes

    def test_render_worker_uses_npm_install_and_badge(self):
        config = APP_CONFIGS["worker"]
        release_tag = ReleaseTag(tag="worker/v1.3.1", package_key="worker", version="1.3.1")

        notes = render_release_notes(release_tag, config, None, [], [])

        assert "npm install -g unifi-mcp-worker@1.3.1" in notes
        assert "https://img.shields.io/npm/v/unifi-mcp-worker" in notes
        assert "https://www.npmjs.com/package/unifi-mcp-worker/v/1.3.1" in notes


def _authored(sha, subject, files, email, name="Some One", group="Protect MCP"):
    return ClassifiedCommit(
        commit=CommitInfo(sha=sha, subject=subject, files=files, author_name=name, author_email=email),
        group_title=group,
    )


class TestAttribution:
    def test_github_handle_from_modern_noreply_email(self):
        assert _mod.github_handle("53508749+rmaher001@users.noreply.github.com", "Richard Maher") == "@rmaher001"

    def test_github_handle_from_legacy_noreply_email(self):
        assert _mod.github_handle("rmaher001@users.noreply.github.com", "Richard Maher") == "@rmaher001"

    def test_github_handle_falls_back_to_name_for_real_email(self):
        assert _mod.github_handle("richard@ram6.com", "Richard Maher") == "Richard Maher"

    def test_render_credits_author_per_line(self):
        config = APP_CONFIGS["protect"]
        release_tag = ReleaseTag(tag="protect/v0.4.4", package_key="protect", version="0.4.4")
        relevant = [
            _authored(
                "0f109f6abc",
                "feat(protect): list known license plates (#311)",
                ("apps/protect/src/x.py",),
                "53508749+rmaher001@users.noreply.github.com",
            )
        ]

        notes = render_release_notes(release_tag, config, "protect/v0.4.3", relevant, [])

        assert "by @rmaher001" in notes
        assert "feat(protect): list known license plates" in notes

    def test_render_emits_new_contributors_section(self):
        config = APP_CONFIGS["protect"]
        release_tag = ReleaseTag(tag="protect/v0.4.4", package_key="protect", version="0.4.4")
        relevant = [
            _authored(
                "0f109f6abc",
                "feat(protect): list known license plates (#311)",
                ("apps/protect/src/x.py",),
                "53508749+rmaher001@users.noreply.github.com",
            )
        ]

        notes = render_release_notes(
            release_tag,
            config,
            "protect/v0.4.3",
            relevant,
            [],
            new_contributors=[("@rmaher001", "311")],
        )

        assert "## New Contributors" in notes
        assert "@rmaher001 made their first contribution in" in notes
        assert "[#311](https://github.com/sirkirby/unifi-mcp/pull/311)" in notes

    def test_compute_new_contributors_flags_first_timers_only(self):
        relevant = [
            _authored(
                "abc",
                "feat(protect): plates (#311)",
                ("apps/protect/src/x.py",),
                "53508749+rmaher001@users.noreply.github.com",
            )
        ]

        new_first = _mod.compute_new_contributors(relevant, prior_emails=set())
        assert new_first == [("@rmaher001", "311")]

        returning = _mod.compute_new_contributors(
            relevant, prior_emails={"53508749+rmaher001@users.noreply.github.com"}
        )
        assert returning == []


def test_sitemanager_tag_parsing() -> None:
    tag = parse_release_tag("sitemanager/v0.1.0")
    assert tag == ReleaseTag(tag="sitemanager/v0.1.0", package_key="sitemanager", version="0.1.0")
    with pytest.raises(ValueError, match="Unsupported release tag"):
        parse_release_tag("sitemanager/0.1.0")


def test_drive_tag_parsing_and_scope() -> None:
    tag = parse_release_tag("drive/v0.1.0")
    assert tag == ReleaseTag(tag="drive/v0.1.0", package_key="drive", version="0.1.0")
    assert "drive" in _mod.PRODUCT_KEYS
    assert APP_CONFIGS["drive"].path_groups[0].patterns == ("apps/drive/",)


@pytest.mark.parametrize(
    "path,group",
    [
        ("apps/sitemanager/src/unifi_sitemanager_mcp/main.py", "Site Manager MCP"),
        ("plugins/unifi-sitemanager/skills/unifi-sitemanager/SKILL.md", "Site Manager MCP"),
        ("packages/unifi-core/src/unifi_core/sitemanager/models/hosts.py", "Shared Libraries"),
        ("packages/unifi-mcp-shared/src/unifi_mcp_shared/meta_tools.py", "Shared Libraries"),
        (".github/workflows/release-sitemanager.yml", "Release Infrastructure"),
        ("apps/network/src/unifi_network_mcp/main.py", None),
        ("plugins/unifi-access/skills/unifi-access/SKILL.md", None),
        ("apps/sitemanager-other/main.py", None),
        ("plugins/unifi-sitemanager-other/SKILL.md", None),
    ],
)
def test_sitemanager_release_path_scope(path: str, group: str | None) -> None:
    classified = classify_commit(
        CommitInfo(sha="abc123", subject="feat: fixture change", files=(path,)), APP_CONFIGS["sitemanager"]
    )
    assert (classified.group_title if classified else None) == group


def test_sitemanager_first_release_has_no_previous_tag(monkeypatch) -> None:
    calls = []

    def fake_git(args):
        calls.append(args)
        if args[0] == "tag":
            assert args == ["tag", "--list", "sitemanager/v*", "--sort=-version:refname"]
            return "sitemanager/v0.1.0"
        if args[0] == "log":
            assert args[-1] == "sitemanager/v0.1.0"
            return "abc123\0feat(sitemanager): add inventory\0Fixture\0fixture@example.invalid"
        assert args == ["diff-tree", "--no-commit-id", "--name-only", "-r", "abc123"]
        return "apps/sitemanager/src/unifi_sitemanager_mcp/main.py"

    monkeypatch.setattr(_mod, "run_git", fake_git)
    assert _mod.find_previous_tag("sitemanager/v0.1.0", APP_CONFIGS["sitemanager"]) is None
    notes = _mod.generate_notes("sitemanager/v0.1.0")
    assert APP_CONFIGS["sitemanager"].display_name == "UniFi Site Manager MCP"
    assert "uvx unifi-sitemanager-mcp==0.1.0" in notes
    assert "### Site Manager MCP" in notes
    assert "feat(sitemanager): add inventory" in notes
    assert "commits/sitemanager/v0.1.0" in notes
    assert "compare/" not in notes
    assert len(calls) == 4


def test_innerspace_tag_parsing() -> None:
    tag = parse_release_tag("innerspace/v0.1.0")
    assert tag == ReleaseTag(tag="innerspace/v0.1.0", package_key="innerspace", version="0.1.0")
    with pytest.raises(ValueError, match="Unsupported release tag"):
        parse_release_tag("innerspace/0.1.0")


@pytest.mark.parametrize(
    "path,group",
    [
        ("apps/innerspace/src/unifi_innerspace_mcp/main.py", "InnerSpace MCP"),
        ("plugins/unifi-innerspace/skills/unifi-innerspace/SKILL.md", "InnerSpace MCP"),
        ("plugins/unifi-innerspace-other/SKILL.md", None),
        ("packages/unifi-core/src/unifi_core/innerspace/models/floor_plans.py", "Shared Libraries"),
        ("packages/unifi-mcp-shared/src/unifi_mcp_shared/meta_tools.py", "Shared Libraries"),
        (".github/workflows/release-innerspace.yml", "Release Infrastructure"),
        ("apps/network/src/unifi_network_mcp/main.py", None),
        ("plugins/unifi-access/skills/unifi-access/SKILL.md", None),
        ("apps/innerspace-other/main.py", None),
    ],
)
def test_innerspace_release_path_scope(path: str, group: str | None) -> None:
    classified = classify_commit(
        CommitInfo(sha="abc123", subject="feat: fixture change", files=(path,)), APP_CONFIGS["innerspace"]
    )
    assert (classified.group_title if classified else None) == group


def test_innerspace_release_notes_name_the_package_and_its_bundle() -> None:
    config = APP_CONFIGS["innerspace"]
    assert config.display_name == "UniFi InnerSpace MCP"
    assert config.install_command.format(version="0.1.0") == "uvx unifi-innerspace-mcp==0.1.0"
    plugins = [pattern for group in config.path_groups for pattern in group.patterns if "plugins/" in pattern]
    assert plugins == ["plugins/unifi-innerspace/"]


def test_the_home_image_has_its_own_notes():
    tag = parse_release_tag("home/v0.1.0")
    assert (tag.package_key, tag.version) == ("home", "0.1.0")
    config = APP_CONFIGS["home"]
    assert config.install_command.format(version=tag.version) == "docker pull ghcr.io/sirkirby/unifi-mcp:0.1.0"


@pytest.mark.parametrize(
    ("subject", "path", "group"),
    [
        ("feat(home): guided setup", "apps/home/src/unifi_mcp_home/setup.py", "Home container"),
        ("fix(relay): handle reconnects", "packages/unifi-mcp-relay/src/unifi_mcp_relay/client.py", "Relay"),
        ("fix(core): open Protect events", "packages/unifi-core/src/unifi_core/x.py", "Shared Library"),
        ("fix(network): update firewall", "apps/network/src/unifi_network_mcp/tools/firewall.py", "Servers"),
        ("feat(worker): connect a home", "apps/worker/src/commands/connect.mjs", None),
    ],
)
def test_the_home_notes_cover_everything_inside_the_image(subject, path, group):
    classified = classify_commit(CommitInfo(sha="a", subject=subject, files=(path,)), APP_CONFIGS["home"])
    assert (classified.group_title if classified else None) == group


def test_a_change_to_the_home_image_does_not_hide_a_shared_change():
    files = ("apps/home/src/unifi_mcp_home/settings.py", "packages/unifi-mcp-shared/src/unifi_mcp_shared/x.py")
    commit = CommitInfo(sha="a", subject="fix: read settings from a home folder", files=files)
    assert classify_commit(commit, APP_CONFIGS["network"]).group_title == "Shared Libraries"


NOT_FINAL = ("0.2.0-rc.1", "0.2.0-preview.1", "0.2.0b1", "0.2.0.1")


@pytest.mark.parametrize(("version", "stable"), [("0.2.0", True), ("10.20.30", True), *((v, False) for v in NOT_FINAL)])
def test_only_a_final_home_version_becomes_latest(version, stable):
    """The two shell checks in the workflow, run as the workflow runs them."""
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/release-home.yml").read_text()
    checks = re.findall(r"if (\[\[ .* \]\]); then", workflow)
    assert len(checks) == 2 and len(set(checks)) == 1
    result = subprocess.run(["bash", "-c", checks[0]], env={"VERSION": version, "PATH": "/usr/bin:/bin"}, check=False)
    assert (result.returncode == 0) is stable
