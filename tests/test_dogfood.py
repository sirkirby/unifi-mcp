"""The dogfood refresh replaces only this folder's Codex plugins and reports stale servers."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("dogfood", Path(__file__).resolve().parents[1] / "scripts/dogfood.py")
assert spec and spec.loader
dogfood = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = dogfood
spec.loader.exec_module(dogfood)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "repo"
    for name, version, pin in (
        ("unifi-network", "1.28.1", "unifi-network-mcp==0.60.3"),
        ("unifi-access", "1.9.2", None),
    ):
        plugin = root / "plugins" / name
        (plugin / ".codex-plugin").mkdir(parents=True)
        (plugin / ".codex-plugin" / "plugin.json").write_text(json.dumps({"version": version}))
        if pin:
            (plugin / ".mcp.codex.json").write_text(json.dumps({"args": [pin]}))
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    monkeypatch.setattr(dogfood, "ROOT", root.resolve())
    return root


@pytest.fixture
def codex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A codex stand-in that records each call and fails for one plugin."""
    bin_dir, calls = tmp_path / "bin", tmp_path / "calls"
    bin_dir.mkdir()
    (bin_dir / "codex").write_text(
        f'#!/bin/sh\necho "$@" >> {calls}\ncase "$3" in broken*) echo "no such plugin" >&2; exit 1;; esac\n'
    )
    (bin_dir / "codex").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codexhome"))
    (tmp_path / "codexhome").mkdir()
    return calls


def codex_config(repo: Path, source: Path, plugins: str) -> None:
    home = Path(os.environ["CODEX_HOME"])
    (home / "config.toml").write_text(
        f'[marketplaces.unifi-plugins]\nsource_type = "local"\nsource = "{source}"\n{plugins}'
    )


def test_refreshes_enabled_plugins_from_this_folder_only(repo: Path, codex: Path) -> None:
    codex_config(
        repo,
        repo,
        '[plugins."unifi-network@unifi-plugins"]\nenabled = true\n'
        '[plugins."unifi-access@unifi-plugins"]\nenabled = false\n'
        '[plugins."other@elsewhere"]\nenabled = true\n'
        '[plugins."broken@unifi-plugins"]\nenabled = true\n',
    )
    (repo / "plugins/broken/.codex-plugin").mkdir(parents=True)
    (repo / "plugins/broken/.codex-plugin/plugin.json").write_text('{"version": "1.0.0"}')

    lines, ok = dogfood.refresh_codex()

    assert codex.read_text().splitlines() == [
        "plugin add unifi-network@unifi-plugins",
        "plugin add broken@unifi-plugins",
    ]
    assert lines == ["Codex: unifi-network 1.28.1", "Codex: broken was not refreshed: no such plugin"]
    assert ok is False


def test_leaves_codex_alone_when_it_uses_another_source(repo: Path, codex: Path, tmp_path: Path) -> None:
    codex_config(repo, tmp_path / "elsewhere", '[plugins."unifi-network@unifi-plugins"]\nenabled = true\n')

    lines, ok = dogfood.refresh_codex()

    assert not codex.exists() and ok is True
    assert lines[0].startswith("Codex: does not use this folder")


def test_names_servers_open_sessions_still_run(repo: Path) -> None:
    processes = (
        "uv tool uvx unifi-network-mcp==0.60.0\npython unifi-network-mcp[onepassword]==0.60.3\n"
        "uvx unifi-network-mcp[onepassword]==0.58.0\n"
    )

    assert dogfood.outdated_servers(processes) == [
        "Restart open sessions: unifi-network-mcp 0.58.0, 0.60.0 still running, 0.60.3 is current"
    ]
    assert dogfood.outdated_servers("uvx unifi-network-mcp==0.60.3\n") == []


def test_hook_keeps_a_hook_someone_else_installed(repo: Path) -> None:
    hook = repo / ".git/hooks/post-merge"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\necho mine\n")

    assert "already exists" in dogfood.install_hook()
    assert hook.read_text() == "#!/bin/sh\necho mine\n"

    merged = "#!/bin/sh\necho mine\npython scripts/dogfood.py --hook\n"
    hook.write_text(merged)
    assert "among its own commands" in dogfood.install_hook()
    assert hook.read_text() == merged

    hook.unlink()
    assert dogfood.install_hook().startswith("Git hook: refreshes")
    assert "--hook" in hook.read_text() and os.access(hook, os.X_OK)
    assert dogfood.install_hook().startswith("Git hook: refreshes")


def test_hook_does_nothing_off_main(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    subprocess.run(["git", "-C", str(repo), "symbolic-ref", "HEAD", "refs/heads/feature"], check=True)
    monkeypatch.setattr(sys, "argv", ["dogfood.py", "--hook"])
    monkeypatch.setattr(dogfood, "refresh_codex", lambda: pytest.fail("refreshed off main"))

    assert dogfood.main() == 0
    monkeypatch.setattr(sys, "argv", ["dogfood.py"])
    with pytest.raises(SystemExit, match="on feature"):
        dogfood.main()
