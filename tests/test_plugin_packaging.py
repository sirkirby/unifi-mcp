"""Static packaging contract for the Claude Code and Codex plugin marketplaces.

Field rules follow the published manifest references:

- Claude Code: https://code.claude.com/docs/en/plugins-reference and
  https://code.claude.com/docs/en/plugins/marketplace-reference
- Codex: https://developers.openai.com/plugins/build/plugins and
  https://developers.openai.com/plugins/deploy/submission#manifest-fields

These checks prove the repository is internally consistent. They do not prove a
real client installs or launches a bundle.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import plugin_tool_refs  # noqa: E402

CLAUDE_MARKETPLACE = Path(".claude-plugin/marketplace.json")
CODEX_MARKETPLACE = Path(".agents/plugins/marketplace.json")
BUMP_WORKFLOW = Path(".github/workflows/bump-plugin-versions.yml")
CLAUDE_MANIFEST = Path(".claude-plugin/plugin.json")
SUPPORT_DOC = Path("docs/plugin-support.md")

PLUGIN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
KEBAB = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")
# Package pins track server versions independently of plugin versions.
PACKAGE_PIN = re.compile(r"^(unifi-[a-z]+-mcp)\[onepassword\]==(.+)$")
# Advisory plugin-directory checks in `claude plugin validate`; the CLI states they don't change the result.
DIRECTORY_CHECKS = re.compile(
    r"^Plugin directory checks for .*?^These plugin directory checks do not change the result below\.[^\n]*$",
    re.MULTILINE | re.DOTALL,
)
USER_CONFIG_REFERENCE = re.compile(r"^\$\{user_config\.([A-Za-z_][A-Za-z0-9_]*)\}$")
# Variables the servers resolve with resolve_env, where an empty value counts as unset.
EMPTY_IS_UNSET = re.compile(
    r"^UNIFI_(?:NETWORK|PROTECT|ACCESS|SITEMANAGER|DRIVE|INNERSPACE)_(?:HOST|USERNAME|CONSOLE_NAME|CONSOLE_IDENTITY|(?:API_)?SSL_FINGERPRINT|(?:PASSWORD|API_KEY)(?:_FILE|_COMMAND|_REF)?)$|^UNIFI_ONEPASSWORD_TOKEN$"
)
RAW_SECRET = re.compile(r"^UNIFI_(?:NETWORK|PROTECT|ACCESS|SITEMANAGER|DRIVE|INNERSPACE)_(?:PASSWORD|API_KEY)$")
VAULT_TOKEN = "UNIFI_ONEPASSWORD_TOKEN"
# Claude option defaults must match today's closed, preview-first behaviour.
SAFE_DEFAULTS = (
    (
        re.compile(
            r"^UNIFI_POLICY_(?:NETWORK|PROTECT|ACCESS|SITEMANAGER|DRIVE|INNERSPACE)"
            r"_(?:CREATE|UPDATE|DELETE|DESTRUCTIVE)$"
        ),
        False,
    ),
    (re.compile(r"^UNIFI_(?:NETWORK|PROTECT|ACCESS|SITEMANAGER|DRIVE|INNERSPACE)_TOOL_PERMISSION_MODE$"), "confirm"),
    (re.compile(r"^UNIFI_TOOL_REGISTRATION_MODE$"), "lazy"),
)
AGENT_PLUGINS_SCHEMA = "https://agent-plugins.org/schemas/"
CODEX_INSTALL_POLICIES = {"AVAILABLE", "INSTALLED_BY_DEFAULT", "NOT_AVAILABLE"}
CODEX_INTERFACE_FIELDS = ("displayName", "shortDescription", "longDescription", "developerName", "category")


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _relative_dir(root: Path, value: object, where: str, errors: list[str]) -> Path | None:
    """Resolve a ``./``-prefixed path that must stay inside ``root`` and exist."""
    if not isinstance(value, str) or not value.startswith("./"):
        errors.append(f"{where}: path {value!r} must be a string starting with './'")
        return None
    if ".." in Path(value).parts:
        errors.append(f"{where}: path {value!r} must not contain '..'")
        return None
    resolved = (root / value).resolve()
    if not resolved.is_relative_to(root.resolve()):
        errors.append(f"{where}: path {value!r} escapes {root}")
        return None
    if not resolved.exists():
        errors.append(f"{where}: path {value!r} does not exist")
        return None
    return resolved


def claude_marketplace_bundles(root: Path, errors: list[str]) -> dict[str, Path]:
    data = _load(root / CLAUDE_MARKETPLACE)
    where = str(CLAUDE_MARKETPLACE)
    if not PLUGIN_ID.match(data.get("name", "")):
        errors.append(f"{where}: marketplace name {data.get('name')!r} is not a valid plugin id part")
    if not (data.get("owner") or {}).get("name"):
        errors.append(f"{where}: owner.name is required")
    bundles: dict[str, Path] = {}
    for index, entry in enumerate(data.get("plugins", [])):
        name = entry.get("name", "")
        if not PLUGIN_ID.match(name):
            errors.append(f"{where}: plugins[{index}].name {name!r} is not a valid plugin id part")
        if name in bundles:
            errors.append(f"{where}: duplicate plugin name {name!r}")
        source = _relative_dir(root, entry.get("source"), f"{where} plugins[{index}].source", errors)
        if source is not None:
            bundles[name] = source
    return bundles


def codex_marketplace_bundles(root: Path, errors: list[str]) -> dict[str, Path]:
    data = _load(root / CODEX_MARKETPLACE)
    where = str(CODEX_MARKETPLACE)
    if not data.get("name"):
        errors.append(f"{where}: top-level name is required")
    if not (data.get("interface") or {}).get("displayName"):
        errors.append(f"{where}: interface.displayName is required")
    bundles: dict[str, Path] = {}
    for index, entry in enumerate(data.get("plugins", [])):
        entry_where = f"{where} plugins[{index}]"
        name = entry.get("name", "")
        if not KEBAB.match(name):
            errors.append(f"{entry_where}: name {name!r} must be kebab-case")
        if name in bundles:
            errors.append(f"{where}: duplicate plugin name {name!r}")
        source = entry.get("source")
        if isinstance(source, dict):
            if source.get("source") != "local":
                errors.append(f"{entry_where}: only local sources are expected in the repo marketplace")
                continue
            source = source.get("path")
        policy = entry.get("policy") or {}
        if policy.get("installation") not in CODEX_INSTALL_POLICIES:
            errors.append(f"{entry_where}: policy.installation must be one of {sorted(CODEX_INSTALL_POLICIES)}")
        if not policy.get("authentication"):
            errors.append(f"{entry_where}: policy.authentication is required")
        if not entry.get("category"):
            errors.append(f"{entry_where}: category is required")
        resolved = _relative_dir(root, source, f"{entry_where}.source", errors)
        if resolved is not None:
            bundles[name] = resolved
    return bundles


def check_claude_manifest(bundle: Path, expected_name: str | None, errors: list[str]) -> dict | None:
    path = bundle / ".claude-plugin" / "plugin.json"
    where = str(path.relative_to(bundle.parent.parent))
    if not path.is_file():
        errors.append(f"{where}: missing Claude manifest")
        return None
    data = _load(path)
    name = data.get("name", "")
    if not KEBAB.match(name):
        errors.append(f"{where}: name {name!r} must be kebab-case")
    if expected_name is not None and name != expected_name:
        errors.append(f"{where}: name {name!r} does not match marketplace entry {expected_name!r}")
    author = data.get("author")
    if not isinstance(author, dict) or not author.get("name"):
        errors.append(f"{where}: author must be an object with a name")
    for field in ("version", "description"):
        if not isinstance(data.get(field), str) or not data.get(field):
            errors.append(f"{where}: {field} must be a non-empty string")
    if "keywords" in data and not all(isinstance(k, str) for k in data["keywords"]):
        errors.append(f"{where}: keywords must be strings")
    return data


def resolve_codex_manifest(bundle: Path, errors: list[str]) -> dict | None:
    """Select the manifest Codex reads, following the documented fallback order.

    A portable root ``plugin.json`` is canonical. Its inline
    ``extensions.com.openai`` object replaces ``.codex-plugin/plugin.json``;
    when that object is absent the legacy overlay supplies OpenAI settings.
    Without a portable root, ``.codex-plugin/plugin.json`` is the whole manifest.
    """
    where = bundle.name
    portable = bundle / "plugin.json"
    legacy = bundle / ".codex-plugin" / "plugin.json"
    if portable.is_file():
        data = _load(portable)
        if not str(data.get("$schema", "")).startswith(AGENT_PLUGINS_SCHEMA):
            errors.append(f"{where}/plugin.json: portable manifest must declare the Agent Plugins $schema")
        openai = (data.get("extensions") or {}).get("com.openai")
        if isinstance(openai, dict):
            return {"layout": "portable", "identity": data, "openai": openai, "openai_source": portable}
        if legacy.is_file():
            return {"layout": "portable", "identity": data, "openai": _load(legacy), "openai_source": legacy}
        return {"layout": "portable", "identity": data, "openai": {}, "openai_source": None}
    if legacy.is_file():
        data = _load(legacy)
        return {"layout": "legacy", "identity": data, "openai": data, "openai_source": legacy}
    # Codex also accepts a Claude-compatible manifest, but advertised bundles
    # carry explicit Codex listing metadata.
    errors.append(f"{where}: no portable plugin.json or .codex-plugin/plugin.json for Codex")
    return None


def check_codex_manifest(bundle: Path, expected_name: str, errors: list[str]) -> dict | None:
    resolved = resolve_codex_manifest(bundle, errors)
    if resolved is None:
        return None
    where = bundle.name
    identity = resolved["identity"]
    if identity.get("name") != expected_name:
        errors.append(f"{where}: Codex manifest name {identity.get('name')!r} does not match {expected_name!r}")
    if resolved["layout"] == "legacy":
        for field in ("version", "description"):
            if not identity.get(field):
                errors.append(f"{where}: Codex format requires {field}")
        if not (identity.get("author") or {}).get("name"):
            errors.append(f"{where}: Codex format requires author.name")
        skills = identity.get("skills")
        for entry in skills if isinstance(skills, list) else [skills] if skills else []:
            _relative_dir(bundle, entry, f"{where} skills", errors)
        if "mcpServers" in identity:
            _relative_dir(bundle, identity["mcpServers"], f"{where} mcpServers", errors)
        interface = identity.get("interface")
        if not isinstance(interface, dict):
            errors.append(f"{where}: Codex format requires an interface object")
        else:
            for field in CODEX_INTERFACE_FIELDS:
                if not interface.get(field):
                    errors.append(f"{where}: interface.{field} is required")
            if not isinstance(interface.get("capabilities"), list):
                errors.append(f"{where}: interface.capabilities must be a list")
    return resolved


def mcp_config_path(bundle: Path, resolved: dict | None) -> Path:
    if resolved is not None and resolved["layout"] == "portable":
        return bundle / "mcp.json"
    return bundle / (resolved["identity"].get("mcpServers", "./.mcp.json") if resolved else ".mcp.json")


def app_package_names(root: Path) -> dict[str, set[str]]:
    """Map each workspace app package name to its console script names."""
    packages: dict[str, set[str]] = {}
    for pyproject in sorted((root / "apps").glob("*/pyproject.toml")):
        project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {})
        packages[project.get("name", "")] = set(project.get("scripts", {}))
    return packages


def check_mcp_servers(
    path: Path, root: Path, errors: list[str], *, portable: bool, codex: bool = False
) -> dict[str, tuple[str, str]]:
    """Validate stdio launch definitions and return ``{server: (package, version)}``."""
    where = str(path.relative_to(root))
    if not path.is_file():
        errors.append(f"{where}: missing MCP configuration")
        return {}
    data = _load(path)
    if portable and not str(data.get("$schema", "")).startswith(AGENT_PLUGINS_SCHEMA):
        errors.append(f"{where}: portable mcp.json must declare the Agent Plugins $schema")
    packages = app_package_names(root)
    pins: dict[str, tuple[str, str]] = {}
    for server_name, server in (data.get("mcpServers") or {}).items():
        server_where = f"{where} mcpServers.{server_name}"
        if portable and server.get("type") != "stdio":
            errors.append(f"{server_where}: portable mcp.json must declare type 'stdio'")
        if server.get("type", "stdio") != "stdio":
            errors.append(f"{server_where}: expected a stdio server")
        if server.get("command") != "uvx":
            errors.append(f"{server_where}: command must be 'uvx'")
        matches = [PACKAGE_PIN.match(arg) for arg in server.get("args", [])]
        matches = [m for m in matches if m]
        if len(matches) != 1:
            errors.append(f"{server_where}: expected exactly one unifi-*-mcp[onepassword]==<version> pin")
            continue
        package, version = matches[0].groups()
        if not SEMVER.match(version):
            errors.append(f"{server_where}: pin version {version!r} is not X.Y.Z")
        if package not in packages:
            errors.append(f"{server_where}: {package!r} is not a workspace app package")
        elif package not in packages[package]:
            errors.append(f"{server_where}: {package!r} declares no console script of the same name for uvx")
        for key, value in (server.get("env") or {}).items():
            if codex and "${" in str(value):
                errors.append(f"{server_where}: Codex env {key} must not contain interpolation templates")
            elif not codex and not USER_CONFIG_REFERENCE.match(str(value)):
                errors.append(f"{server_where}: env {key} must be a ${{user_config.KEY}} reference, not a literal")
        pins[server_name] = (package, version)
    return pins


def check_claude_user_config(bundle: Path, manifest: dict, errors: list[str]) -> None:
    """Every Claude option variable is declared, safe by default and conflict-free."""
    where = f"{bundle.name}/.claude-plugin/plugin.json"
    schema = manifest.get("userConfig")
    servers = manifest.get("mcpServers") or {}
    if not servers:
        return
    if not isinstance(schema, dict):
        errors.append(f"{where}: an MCP bundle must declare userConfig for its Claude options")
        return
    referenced: set[str] = set()
    for server_name, server in servers.items():
        env = server.get("env") or {}
        for variable, template in env.items():
            match = USER_CONFIG_REFERENCE.match(str(template))
            if not match:
                continue
            option = schema.get(match[1])
            referenced.add(match[1])
            label = f"{where}: option {match[1]!r} for {variable}"
            if not isinstance(option, dict):
                errors.append(f"{label} is not declared")
                continue
            sensitive = option.get("sensitive") is True
            if sensitive != bool(RAW_SECRET.match(variable) or variable == VAULT_TOKEN):
                errors.append(f"{label} must be sensitive exactly when it holds a raw secret")
            if "default" not in option and not EMPTY_IS_UNSET.match(variable):
                errors.append(f"{label} needs a default: the server does not treat an empty value as unset")
            for pattern, safe in SAFE_DEFAULTS:
                if pattern.match(variable) and option.get("default") != safe:
                    errors.append(f"{label} must default to {safe!r}")
        for base in (v for v in env if RAW_SECRET.match(v)):
            for suffix in ("_FILE", "_COMMAND", "_REF"):
                if base + suffix not in env:
                    errors.append(f"{where}: {server_name} maps {base} but not {base + suffix}")
    for option in sorted(set(schema) - referenced):
        errors.append(f"{where}: option {option!r} is declared but no MCP server uses it")


def check_skills(bundle: Path, root: Path, errors: list[str]) -> list[str]:
    names: list[str] = []
    for skill in sorted((bundle / "skills").glob("*/SKILL.md")):
        where = str(skill.relative_to(root))
        text = skill.read_text(encoding="utf-8")
        parts = text.split("---\n", 2)
        if not text.startswith("---\n") or len(parts) < 3:
            errors.append(f"{where}: missing YAML frontmatter")
            continue
        frontmatter = yaml.safe_load(parts[1]) or {}
        if frontmatter.get("name") != skill.parent.name:
            errors.append(f"{where}: frontmatter name must match directory {skill.parent.name!r}")
        if not str(frontmatter.get("description") or "").strip():
            errors.append(f"{where}: frontmatter description is required")
        names.append(skill.parent.name)
    return names


def skills_only(claude_manifest: dict | None, resolved: dict | None, codex_path: Path) -> bool:
    """A bundle that declares no MCP server for any client ships skills only."""
    codex_servers = resolved is not None and resolved["identity"].get("mcpServers")
    return not (claude_manifest or {}).get("mcpServers") and not codex_servers and not codex_path.is_file()


def check_skills_only_dependencies(
    bundle: Path, manifest: dict | None, claude: dict[str, Path], errors: list[str]
) -> None:
    """Skills-only bundles name the MCP plugins they need; Claude Code installs them as dependencies."""
    where = f"{bundle.name}/.claude-plugin/plugin.json"
    dependencies = (manifest or {}).get("dependencies")
    if not isinstance(dependencies, list) or not dependencies:
        errors.append(f"{where}: a skills-only bundle must declare the MCP plugins it needs in dependencies")
        return
    for dependency in dependencies:
        # Bare names resolve in this plugin's own marketplace.
        target = claude.get(dependency) if isinstance(dependency, str) else None
        if target is None:
            errors.append(f"{where}: dependency {dependency!r} is not a plugin in this marketplace")
        elif not (_load(target / CLAUDE_MANIFEST).get("mcpServers")):
            errors.append(f"{where}: dependency {dependency!r} ships no MCP server")


def packaging_errors(root: Path) -> list[str]:
    errors: list[str] = []
    claude = claude_marketplace_bundles(root, errors)
    codex = codex_marketplace_bundles(root, errors)

    for name in sorted(set(claude) ^ set(codex)):
        listed = "Claude" if name in claude else "Codex"
        errors.append(f"{name}: advertised only in the {listed} marketplace")
    for name in sorted(set(claude) & set(codex)):
        if claude[name] != codex[name]:
            errors.append(f"{name}: marketplaces point at different directories")

    advertised = {path.resolve() for path in (*claude.values(), *codex.values())}
    for plugin_dir in sorted((root / "plugins").glob("*/.claude-plugin")):
        if plugin_dir.parent.resolve() not in advertised:
            check_claude_manifest(plugin_dir.parent, None, errors)

    for name in sorted(set(claude) | set(codex)):
        bundle = claude.get(name) or codex[name]
        claude_manifest = check_claude_manifest(bundle, name, errors)
        if claude_manifest is not None:
            check_claude_user_config(bundle, claude_manifest, errors)
        if (bundle / ".mcp.json").exists():
            # OpenClaw merges a root .mcp.json into the bundled Codex server it runs.
            errors.append(f"{name}: root .mcp.json is unsupported; declare Claude Code servers inline")
        resolved = check_codex_manifest(bundle, name, errors)
        portable = resolved is not None and resolved["layout"] == "portable"
        codex_path = mcp_config_path(bundle, resolved)
        if skills_only(claude_manifest, resolved, codex_path):
            check_skills_only_dependencies(bundle, claude_manifest, claude, errors)
            pins = portable_pins = {}
        else:
            # Validate Claude Code's inline servers and the Codex launch file independently.
            pins = check_mcp_servers(bundle / CLAUDE_MANIFEST, root, errors, portable=False)
            portable_pins = check_mcp_servers(codex_path, root, errors, portable=portable, codex=True)
        skills = check_skills(bundle, root, errors)
        if not skills:
            errors.append(f"{name}: bundle ships no skills")
        if pins and f"{name}-setup" not in skills:
            errors.append(f"{name}: MCP bundle has no {name}-setup skill")

        versions = {"Claude manifest": (claude_manifest or {}).get("version")}
        if resolved is not None:
            versions["Codex manifest"] = resolved["identity"].get("version")
        if pins != portable_pins:
            errors.append(f"{name}: mismatched client pins")
        if len(set(versions.values())) != 1:
            errors.append(f"{name}: plugin manifests disagree: {versions}")

    return errors


def _copy_packaging_tree(destination: Path) -> Path:
    for relative in (CLAUDE_MARKETPLACE, CODEX_MARKETPLACE, BUMP_WORKFLOW):
        (destination / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / relative, destination / relative)
    for pyproject in (REPO_ROOT / "apps").glob("*/pyproject.toml"):
        target = destination / pyproject.relative_to(REPO_ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(pyproject, target)
    shutil.copytree(REPO_ROOT / "plugins", destination / "plugins", ignore=shutil.ignore_patterns("scripts"))
    return destination


def _edit_json(path: Path, mutate) -> None:
    data = _load(path)
    mutate(data)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _advertised_bundles() -> list[str]:
    return sorted(claude_marketplace_bundles(REPO_ROOT, []))


def _claude_manifest(root: Path, name: str) -> Path:
    return root / "plugins" / name / ".claude-plugin" / "plugin.json"


def _mcp_bundles() -> list[str]:
    return [name for name in _advertised_bundles() if _load(_claude_manifest(REPO_ROOT, name)).get("mcpServers")]


def test_repository_packaging_is_consistent() -> None:
    errors = packaging_errors(REPO_ROOT)

    assert errors == [], "\n".join(errors)


def test_every_advertised_bundle_is_in_both_marketplaces() -> None:
    claude = claude_marketplace_bundles(REPO_ROOT, [])
    codex = codex_marketplace_bundles(REPO_ROOT, [])

    assert claude, "Claude marketplace advertises no bundles"
    assert set(claude) == set(codex)


def test_support_doc_states_python_floor_and_current_versions() -> None:
    doc = (REPO_ROOT / SUPPORT_DOC).read_text(encoding="utf-8")
    floors = {
        tomllib.loads(path.read_text(encoding="utf-8"))["project"]["requires-python"]
        for path in (REPO_ROOT / "apps").glob("*/pyproject.toml")
    }

    assert floors == {">=3.13"}, "update the Python requirement in docs/plugin-support.md"
    assert "Python 3.13" in doc
    for label in ("`tested`", "`unsupported`", "`not tested`"):
        assert label in doc


def test_support_doc_states_setup_helper_runtime() -> None:
    doc = (REPO_ROOT / SUPPORT_DOC).read_text(encoding="utf-8")
    helpers = sorted((REPO_ROOT / "plugins").glob("*/scripts/*.sh")) + sorted(
        (REPO_ROOT / "plugins").glob("*/scripts/*.ps1")
    )
    floors = {
        match
        for helper in helpers
        for match in re.findall(r"sys\.version_info >= \((\d+), (\d+)\)", helper.read_text(encoding="utf-8"))
    }

    assert helpers, "no setup helpers found"
    assert len(floors) == 1, f"setup helpers disagree on the Python floor: {floors}"
    major, minor = floors.pop()
    assert f"Python {major}.{minor} or newer on `PATH`, or `uv`" in doc
    assert "needs `python3`" not in doc


@pytest.mark.parametrize("name", _advertised_bundles())
def test_setup_skill_names_the_scoped_claude_reconnect(name: str) -> None:
    bundle = REPO_ROOT / "plugins" / name
    servers = _load(bundle / CLAUDE_MANIFEST).get("mcpServers") or {}
    if not servers:
        pytest.skip("bundle declares no MCP server")
    skill = (bundle / "skills" / f"{name}-setup" / "SKILL.md").read_text(encoding="utf-8")

    for server in servers:
        # Claude Code registers plugin servers as plugin:<plugin>:<server>; a cached
        # start failure is retried only by an explicit reconnect of that name.
        assert f"/mcp reconnect plugin:{name}:{server}" in skill


@pytest.mark.parametrize("name", _advertised_bundles())
def test_bundle_skill_frontmatter_is_valid(name: str) -> None:
    errors: list[str] = []

    assert check_skills(REPO_ROOT / "plugins" / name, REPO_ROOT, errors)
    assert errors == []


def test_broken_marketplace_source_path_is_reported(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    _edit_json(root / CLAUDE_MARKETPLACE, lambda d: d["plugins"][0].update(source="./plugins/missing"))

    errors = packaging_errors(root)

    assert any("'./plugins/missing' does not exist" in error for error in errors)


def test_source_path_outside_marketplace_root_is_reported(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    _edit_json(root / CODEX_MARKETPLACE, lambda d: d["plugins"][0]["source"].update(path="./../elsewhere"))

    errors = packaging_errors(root)

    assert any("must not contain '..'" in error for error in errors)


def test_package_pin_drift_is_reported(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    name = _advertised_bundles()[0]
    mcp = root / "plugins" / name / CLAUDE_MANIFEST

    def bump(data: dict) -> None:
        server = next(iter(data["mcpServers"].values()))
        server["args"] = [re.sub(r"==.*$", "==999.0.0", arg) for arg in server["args"]]

    _edit_json(mcp, bump)

    errors = packaging_errors(root)

    assert any(f"{name}: mismatched client pins" in error for error in errors)


def test_unknown_package_name_is_reported(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    name = _advertised_bundles()[0]

    def rename(data: dict) -> None:
        server = next(iter(data["mcpServers"].values()))
        server["args"] = [re.sub(r"^unifi-[a-z]+-mcp", "unifi-bogus-mcp", arg) for arg in server["args"]]

    _edit_json(root / "plugins" / name / CLAUDE_MANIFEST, rename)

    errors = packaging_errors(root)

    assert any("'unifi-bogus-mcp' is not a workspace app package" in error for error in errors)


def test_literal_env_value_is_reported(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    name = _advertised_bundles()[0]
    _edit_json(
        root / "plugins" / name / CLAUDE_MANIFEST,
        lambda d: next(iter(d["mcpServers"].values()))["env"].update(UNIFI_HOST="192.0.2.1"),
    )

    errors = packaging_errors(root)

    assert any("env UNIFI_HOST must be a ${user_config.KEY} reference" in error for error in errors)


def test_bundle_missing_from_one_marketplace_is_reported(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    name = _advertised_bundles()[0]
    _edit_json(root / CODEX_MARKETPLACE, lambda d: d.update(plugins=[p for p in d["plugins"] if p["name"] != name]))

    errors = packaging_errors(root)

    assert f"{name}: advertised only in the Claude marketplace" in errors


def test_release_workflow_delegates_to_version_module() -> None:
    workflow = yaml.safe_load((REPO_ROOT / BUMP_WORKFLOW).read_text())
    runs = [step.get("run", "") for job in workflow["jobs"].values() for step in job["steps"]]
    assert any("python3 scripts/plugin_versions.py sync" in run for run in runs)


def test_claude_author_string_is_reported(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    _edit_json(
        root / "plugins" / "unifi-intelligence" / ".claude-plugin" / "plugin.json", lambda d: d.update(author="x")
    )

    errors = packaging_errors(root)

    assert any("unifi-intelligence/.claude-plugin/plugin.json: author must be an object" in error for error in errors)


@pytest.mark.parametrize(
    ("dependencies", "expected"),
    [
        (None, "must declare the MCP plugins it needs in dependencies"),
        (["unifi-network", "unifi-nonexistent"], "dependency 'unifi-nonexistent' is not a plugin in this marketplace"),
        (["unifi-network@other-marketplace"], "is not a plugin in this marketplace"),
    ],
)
def test_skills_only_bundle_dependencies_are_checked(tmp_path: Path, dependencies, expected: str) -> None:
    root = _copy_packaging_tree(tmp_path)

    def mutate(data: dict) -> None:
        data.pop("dependencies", None)
        if dependencies is not None:
            data["dependencies"] = dependencies

    _edit_json(_claude_manifest(root, "unifi-intelligence"), mutate)

    errors = packaging_errors(root)

    assert any(expected in error for error in errors), errors


def test_skills_only_bundle_cannot_depend_on_another_skills_only_bundle(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    _edit_json(_claude_manifest(root, "unifi-intelligence"), lambda d: d.update(dependencies=["unifi-intelligence"]))

    errors = packaging_errors(root)

    assert any("dependency 'unifi-intelligence' ships no MCP server" in error for error in errors), errors


def test_listed_skills_only_bundle_depends_on_the_network_and_protect_plugins() -> None:
    manifest = _load(_claude_manifest(REPO_ROOT, "unifi-intelligence"))

    assert manifest["dependencies"] == ["unifi-network", "unifi-protect"]
    assert "unifi-intelligence" in _advertised_bundles()
    assert "unifi-intelligence" not in _mcp_bundles()
    # Codex and OpenClaw install no plugin dependencies; the listing says what to install.
    codex = _load(REPO_ROOT / "plugins/unifi-intelligence/.codex-plugin/plugin.json")
    for text in (codex["description"], codex["interface"]["longDescription"]):
        assert "UniFi Network" in text or "unifi-network" in text
        assert "UniFi Protect" in text or "unifi-protect" in text


def test_legacy_codex_manifest_is_used_without_portable_root(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    name = _advertised_bundles()[0]
    errors: list[str] = []

    resolved = check_codex_manifest(root / "plugins" / name, name, errors)

    assert errors == []
    assert resolved is not None
    assert resolved["layout"] == "legacy"
    assert resolved["openai_source"] == root / "plugins" / name / ".codex-plugin" / "plugin.json"
    assert mcp_config_path(root / "plugins" / name, resolved).name == ".mcp.codex.json"


def test_legacy_manifest_with_missing_skills_path_is_reported(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    name = _advertised_bundles()[0]
    _edit_json(root / "plugins" / name / ".codex-plugin" / "plugin.json", lambda d: d.update(skills="./nope/"))

    errors = packaging_errors(root)

    assert any(f"{name} skills: path './nope/' does not exist" in error for error in errors)


def test_portable_root_takes_precedence_and_falls_back_to_legacy_overlay(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    name = _advertised_bundles()[0]
    bundle = root / "plugins" / name
    legacy = _load(bundle / ".codex-plugin" / "plugin.json")
    portable = {"$schema": f"{AGENT_PLUGINS_SCHEMA}1.0.0/plugin.schema.json", "name": name}
    portable.update({key: legacy[key] for key in ("version", "description", "author")})
    (bundle / "plugin.json").write_text(json.dumps(portable), encoding="utf-8")
    errors: list[str] = []

    resolved = check_codex_manifest(bundle, name, errors)

    assert errors == []
    assert resolved is not None
    assert resolved["layout"] == "portable"
    assert resolved["openai_source"] == bundle / ".codex-plugin" / "plugin.json"
    assert mcp_config_path(bundle, resolved).name == "mcp.json"


def test_inline_openai_extension_replaces_legacy_overlay(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    name = _advertised_bundles()[0]
    bundle = root / "plugins" / name
    interface = {"displayName": "Inline"}
    portable = {
        "$schema": f"{AGENT_PLUGINS_SCHEMA}1.0.0/plugin.schema.json",
        "name": name,
        "extensions": {"com.openai": {"interface": interface}},
    }
    (bundle / "plugin.json").write_text(json.dumps(portable), encoding="utf-8")

    resolved = resolve_codex_manifest(bundle, [])

    assert resolved is not None
    assert resolved["openai_source"] == bundle / "plugin.json"
    assert resolved["openai"]["interface"] == interface


def test_portable_layout_requires_schema_mcp_json_and_release_sync(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    name = _advertised_bundles()[0]
    bundle = root / "plugins" / name
    legacy = _load(bundle / ".codex-plugin" / "plugin.json")
    (bundle / "plugin.json").write_text(
        json.dumps({"name": name, "version": legacy["version"], "description": legacy["description"]}),
        encoding="utf-8",
    )

    errors = packaging_errors(root)

    assert f"{name}/plugin.json: portable manifest must declare the Agent Plugins $schema" in errors
    assert any("mcp.json: missing MCP configuration" in error for error in errors)


def test_bundle_without_any_codex_manifest_is_reported(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    name = _advertised_bundles()[0]
    (root / "plugins" / name / ".codex-plugin" / "plugin.json").unlink()

    errors = packaging_errors(root)

    assert f"{name}: no portable plugin.json or .codex-plugin/plugin.json for Codex" in errors


@pytest.mark.parametrize("name", _mcp_bundles())
def test_codex_launch_avoids_literal_credential_templates(name: str) -> None:
    bundle = REPO_ROOT / "plugins" / name
    resolved = check_codex_manifest(bundle, name, [])
    config = _load(mcp_config_path(bundle, resolved))
    for server in config["mcpServers"].values():
        # Settings come from the per-user file setup writes; the entry only names it.
        assert set(server.get("env") or {}) <= {"UNIFI_SETTINGS_FILE"}
        assert "${" not in json.dumps(server)


@pytest.mark.parametrize("name", _mcp_bundles())
def test_codex_bundled_server_reads_the_setup_settings_file(name: str) -> None:
    bundle = REPO_ROOT / "plugins" / name
    path = mcp_config_path(bundle, check_codex_manifest(bundle, name, []))
    servers = _load(path)["mcpServers"]
    if not servers:
        pytest.skip("bundle declares no MCP server")
    (server,) = servers.values()
    product = name.removeprefix("unifi-")
    spec = importlib.util.spec_from_file_location("bundle_setup_config", bundle / "scripts" / "setup_config.py")
    setup_config = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(setup_config)

    assert server["env"] == {"UNIFI_SETTINGS_FILE": f"~/.config/unifi-mcp/{product}.env"}
    # The server expands ~ with the home directory; setup writes the same file.
    expected = Path(server["env"]["UNIFI_SETTINGS_FILE"]).expanduser()
    assert setup_config.settings_path(product.upper()) == expected


def test_codex_template_regression_is_reported(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    name = _advertised_bundles()[0]
    bundle = root / "plugins" / name
    # Claude Code's option templates must never reach the file Codex and OpenClaw launch.
    _edit_json(bundle / ".mcp.codex.json", lambda d: d.update(mcpServers=_load(bundle / CLAUDE_MANIFEST)["mcpServers"]))

    assert any("Codex env" in error for error in packaging_errors(root))


def test_root_mcp_json_is_reported(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    name = _advertised_bundles()[0]
    bundle = root / "plugins" / name
    (bundle / ".mcp.json").write_text(json.dumps({"mcpServers": _load(bundle / CLAUDE_MANIFEST)["mcpServers"]}))

    assert f"{name}: root .mcp.json is unsupported; declare Claude Code servers inline" in packaging_errors(root)


def test_codex_package_pin_drift_is_reported(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    name = _advertised_bundles()[0]
    bundle = root / "plugins" / name
    path = mcp_config_path(bundle, check_codex_manifest(bundle, name, []))
    _edit_json(path, lambda d: next(iter(d["mcpServers"].values())).update(args=[name + "-mcp[onepassword]==999.0.0"]))

    assert any("mismatched client pins" in error for error in packaging_errors(root))


@pytest.mark.parametrize("name", _mcp_bundles())
@pytest.mark.parametrize("filename", [".mcp.codex.json", ".claude-plugin/plugin.json"])
def test_every_client_package_pin_agrees(name: str, filename: str) -> None:
    bundle = REPO_ROOT / "plugins" / name
    expected = check_mcp_servers(bundle / CLAUDE_MANIFEST, REPO_ROOT, [], portable=False)
    pins = check_mcp_servers(bundle / filename, REPO_ROOT, [], portable=False, codex="codex" in filename)

    assert pins == expected


# Site Manager carries no policy or permission options.
CONSOLE_POLICY_BUNDLES = [name for name in _mcp_bundles() if name != "unifi-sitemanager"]


@pytest.mark.parametrize("name", CONSOLE_POLICY_BUNDLES)
def test_unsafe_claude_option_default_is_reported(tmp_path: Path, name: str) -> None:
    root = _copy_packaging_tree(tmp_path)
    _edit_json(_claude_manifest(root, name), lambda d: d["userConfig"]["policy_delete"].update(default=True))

    errors = packaging_errors(root)

    assert any("'policy_delete'" in error and "must default to False" in error for error in errors)


def test_unsafe_claude_data_erasing_default_is_reported(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    _edit_json(
        _claude_manifest(root, "unifi-network"), lambda d: d["userConfig"]["policy_destructive"].update(default=True)
    )

    errors = packaging_errors(root)

    assert any("'policy_destructive'" in error and "must default to False" in error for error in errors)


@pytest.mark.parametrize("name", _mcp_bundles())
def test_claude_offers_the_data_erasing_switch_exactly_where_the_server_gates_a_tool(name: str) -> None:
    """Claude Code passes only declared options, so a gate with no option can never be opened there.

    The workspace manifest counts, so the change that adds the first gated tool also adds the option
    before the release writeback moves the plugin's pin. The pinned release counts too, since that is
    the server users run: the option stays until the pin moves past the last gated tool.
    """
    product = name.removeprefix("unifi-")
    server_gate = f"UNIFI_POLICY_{product.upper()}_DESTRUCTIVE"
    workspace = _load(REPO_ROOT / f"apps/{product}/src/unifi_{product}_mcp/tools_manifest.json")
    _, pinned = plugin_tool_refs.pinned_manifest(REPO_ROOT, product)
    gated = sorted(
        {
            tool["name"]
            for manifest in (workspace, pinned)
            for tool in manifest["tools"]
            if server_gate in (tool.get("destructive_gate") or [])
        }
    )
    claude = _load(_claude_manifest(REPO_ROOT, name))
    env = claude["mcpServers"][name].get("env") or {}

    expected = "${user_config.policy_destructive}" if gated else None
    assert env.get(server_gate) == expected, f"{name}: tools behind {server_gate}: {gated}"
    assert ("policy_destructive" in claude["userConfig"]) == bool(gated)


@pytest.mark.parametrize("name", _mcp_bundles())
def test_no_client_exposes_the_deprecated_auto_confirm_switch(name: str) -> None:
    bundle = REPO_ROOT / "plugins" / name
    assert "auto_confirm" not in _load(_claude_manifest(REPO_ROOT, name))["userConfig"]
    for filename in (".claude-plugin/plugin.json", ".mcp.codex.json"):
        assert "UNIFI_AUTO_CONFIRM" not in (bundle / filename).read_text(encoding="utf-8")


def test_claude_option_errors_are_reported(tmp_path: Path) -> None:
    root = _copy_packaging_tree(tmp_path)
    name = _mcp_bundles()[0]

    def mutate(data: dict) -> None:
        options = data["userConfig"]
        options["permission_mode"].pop("default")
        options["password_file"]["sensitive"] = True
        options.pop("host")
        options["unused"] = {"type": "string", "title": "Unused", "description": "Unused"}

    _edit_json(_claude_manifest(root, name), mutate)

    errors = packaging_errors(root)

    assert any("'permission_mode'" in error and "needs a default" in error for error in errors)
    assert any("'password_file'" in error and "must be sensitive exactly" in error for error in errors)
    assert any("'host'" in error and "is not declared" in error for error in errors)
    assert any("'unused' is declared but no MCP server uses it" in error for error in errors)


@pytest.mark.skipif(shutil.which("claude") is None, reason="claude CLI not installed")
@pytest.mark.parametrize("name", _advertised_bundles())
def test_claude_plugin_validate_passes(tmp_path: Path, name: str) -> None:
    # A private HOME keeps the check away from the developer's Claude settings.
    result = subprocess.run(
        ["claude", "plugin", "validate", str(REPO_ROOT / "plugins" / name)],
        env={"HOME": str(tmp_path), "PATH": os.environ["PATH"]},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0 and "Validation passed" in result.stdout, result.stdout + result.stderr
    assert "warning" not in DIRECTORY_CHECKS.sub("", result.stdout).lower(), result.stdout


def _claude_server_env(name: str, values: dict[str, str]) -> dict[str, str]:
    """The env Claude hands the server: saved values, else defaults, else empty."""
    options = _load(_claude_manifest(REPO_ROOT, name))["userConfig"]
    server = next(iter(_load(_claude_manifest(REPO_ROOT, name))["mcpServers"].values()))
    env = {}
    for variable, template in server["env"].items():
        option = USER_CONFIG_REFERENCE.match(template)[1]
        default = options[option].get("default", "")
        value = values.get(option, default)
        env[variable] = str(value).lower() if isinstance(value, bool) else str(value)
    return env


@pytest.mark.parametrize("name", [name for name in CONSOLE_POLICY_BUNDLES if name != "unifi-drive"])
def test_claude_options_resolve_like_unset_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, name: str
) -> None:
    bootstrap = pytest.importorskip("unifi_mcp_shared.bootstrap")
    policy_gate = pytest.importorskip("unifi_core.policy_gate")
    # Resolve as a fresh process would: no .env provenance left by another test's server start.
    monkeypatch.setattr(bootstrap, "_TRUSTED_VARS", None)
    product = name.removeprefix("unifi-").upper()
    password = tmp_path / "password"
    password.write_text("FAKE-file-password\n", encoding="utf-8")
    shared = tmp_path / "shared"
    shared.write_text("FAKE-shared-password", encoding="utf-8")
    # Project settings from an earlier plugin version, inherited by the server process.
    inherited = {
        f"UNIFI_{product}_HOST": "192.0.2.50",
        f"UNIFI_{product}_PASSWORD_COMMAND": "/bin/false",
        "UNIFI_PASSWORD_FILE": str(shared),
        "UNIFI_SSL_FINGERPRINT": "shared-pin",
    }
    for key in [k for k in os.environ if k.startswith("UNIFI_")]:
        monkeypatch.delenv(key)
    logger = logging.getLogger("test")

    def resolve(values: dict[str, str]) -> None:
        for key in [k for k in os.environ if k.startswith("UNIFI_")]:
            monkeypatch.delenv(key)
        for key, value in {**inherited, **_claude_server_env(name, values)}.items():
            monkeypatch.setenv(key, value)

    resolve({"host": "192.0.2.10", "password_file": str(password)})
    assert bootstrap.resolve_env("host", env_prefix=product, logger=logger) == "192.0.2.10"
    # The option's empty siblings mask the inherited command: no ambiguity at the product level.
    assert bootstrap.resolve_env("password", env_prefix=product, logger=logger) == "FAKE-file-password"
    assert bootstrap.resolve_env("api_key", env_prefix=product, logger=logger) is None
    checker = policy_gate.PolicyGateChecker(product)
    assert not any(checker.check("any_category", action) for action in ("create", "update", "delete"))
    assert policy_gate.resolve_permission_mode(product) == "confirm"
    assert bootstrap.validate_registration_mode(logger) == "lazy"
    # A default setup must not trip the deprecated auto-confirm warning at startup.
    assert "UNIFI_AUTO_CONFIRM" not in _claude_server_env(name, {})
    with caplog.at_level(logging.WARNING):
        policy_gate.check_deprecated_env_vars(product, logger)
    assert "deprecated" not in caplog.text.lower()

    resolve({})
    # Unset options behave as unset variables: the shared level still applies.
    assert bootstrap.resolve_env("host", env_prefix=product, logger=logger) is None
    assert bootstrap.resolve_env("password", env_prefix=product, logger=logger) == "FAKE-shared-password"
    assert bootstrap.resolve_env("ssl_fingerprint", env_prefix=product, logger=logger) == "shared-pin"

    # A certificate pin option overrides the shared pin for this server only.
    resolve({"ssl_fingerprint": "plugin-pin", "api_ssl_fingerprint": "api-pin"})
    assert bootstrap.resolve_env("ssl_fingerprint", env_prefix=product, logger=logger) == "plugin-pin"
    # Access pins its API key port on its own; the shared pin never reaches that port.
    api_pin = "api-pin" if product == "ACCESS" else None
    assert bootstrap.resolve_env("api_ssl_fingerprint", env_prefix=product, logger=logger) == api_pin

    resolve({"policy_update": True, "permission_mode": "bypass", "registration_mode": "eager"})
    assert checker.check("any_category", "update") and not checker.check("any_category", "delete")
    assert policy_gate.resolve_permission_mode(product) == "bypass"
    assert bootstrap.validate_registration_mode(logger) == "eager"


def test_sitemanager_is_a_key_only_read_only_bundle() -> None:
    bundle = REPO_ROOT / "plugins/unifi-sitemanager"
    claude = _load(bundle / CLAUDE_MANIFEST)
    codex = _load(bundle / ".codex-plugin/plugin.json")
    assert set(claude["userConfig"]) == {
        "api_key",
        "api_key_file",
        "api_key_command",
        "api_key_ref",
        "onepassword_token",
        "connect_on_first_use",
    }
    assert claude["userConfig"]["api_key"]["sensitive"] is True
    assert claude["version"] == codex["version"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", claude["version"])
    assert set(claude["mcpServers"]["unifi-sitemanager"]["env"]) == {
        "UNIFI_SITEMANAGER_API_KEY",
        "UNIFI_SITEMANAGER_API_KEY_FILE",
        "UNIFI_SITEMANAGER_API_KEY_COMMAND",
        "UNIFI_SITEMANAGER_API_KEY_REF",
        "UNIFI_ONEPASSWORD_TOKEN",
        "UNIFI_DEFER_CONTROLLER_INIT",
    }
    assert codex["interface"]["capabilities"] == ["Interactive", "Read"]
    pins = set()
    for filename in (".mcp.codex.json", ".claude-plugin/plugin.json"):
        server = _load(bundle / filename)["mcpServers"]["unifi-sitemanager"]
        assert server["args"][:2] == ["--python-preference", "system"] and len(server["args"]) == 3
        assert re.fullmatch(r"unifi-sitemanager-mcp\[onepassword\]==\d+\.\d+\.\d+", server["args"][2])
        pins.add(server["args"][2])
        assert not server.get("env_vars")
    assert len(pins) == 1
    assert sorted(p.name for p in (bundle / "skills").iterdir()) == ["unifi-sitemanager", "unifi-sitemanager-setup"]
    for filename in (".mcp.json", "hooks.json", "README.md"):
        assert not (bundle / filename).exists()
    assert claude["icon"] == codex["interface"]["logo"] == codex["interface"]["composerIcon"] == "./assets/icon.png"
    assert "sitemanager" in claude["hooks"]["SessionStart"][0]["hooks"][0]["command"]


def test_drive_bundle_connects_to_the_nas_with_its_own_settings_only() -> None:
    bundle = REPO_ROOT / "plugins/unifi-drive"
    claude = _load(bundle / CLAUDE_MANIFEST)
    codex = _load(bundle / ".codex-plugin/plugin.json")
    env = claude["mcpServers"]["unifi-drive"]["env"]
    # The NAS is its own console with no API key: only Drive-scoped connection settings reach the server.
    assert {v for v in env if v.startswith("UNIFI_DRIVE_")} == {
        "UNIFI_DRIVE_HOST",
        "UNIFI_DRIVE_USERNAME",
        "UNIFI_DRIVE_PASSWORD",
        "UNIFI_DRIVE_PASSWORD_FILE",
        "UNIFI_DRIVE_PASSWORD_COMMAND",
        "UNIFI_DRIVE_PASSWORD_REF",
        "UNIFI_DRIVE_PORT",
        "UNIFI_DRIVE_VERIFY_SSL",
        "UNIFI_DRIVE_SSL_FINGERPRINT",
        "UNIFI_DRIVE_CONSOLE_NAME",
        "UNIFI_DRIVE_CONSOLE_IDENTITY",
        "UNIFI_DRIVE_TOOL_PERMISSION_MODE",
    }
    assert set(env) - {v for v in env if v.startswith(("UNIFI_DRIVE_", "UNIFI_POLICY_DRIVE_"))} == {
        "UNIFI_TOOL_REGISTRATION_MODE",
        "UNIFI_ONEPASSWORD_TOKEN",
        "UNIFI_DEFER_CONTROLLER_INIT",
    }
    assert claude["userConfig"]["password"]["sensitive"] is True
    assert claude["version"] == codex["version"]
    assert codex["interface"]["capabilities"] == ["Interactive", "Read", "Write"]
    pins = set()
    for filename in (".mcp.codex.json", ".claude-plugin/plugin.json"):
        server = _load(bundle / filename)["mcpServers"]["unifi-drive"]
        assert server["args"][:2] == ["--python-preference", "system"] and len(server["args"]) == 3
        assert re.fullmatch(r"unifi-drive-mcp\[onepassword\]==\d+\.\d+\.\d+", server["args"][2])
        pins.add(server["args"][2])
    assert len(pins) == 1
    # No support-bundle tool, so no support skill.
    assert sorted(p.name for p in (bundle / "skills").iterdir()) == ["unifi-drive", "unifi-drive-setup"]
    for filename in (".mcp.json", "hooks.json", "README.md"):
        assert not (bundle / filename).exists()
    assert claude["icon"] == codex["interface"]["logo"] == codex["interface"]["composerIcon"] == "./assets/icon.png"
    assert "drive" in claude["hooks"]["SessionStart"][0]["hooks"][0]["command"]


def test_drive_claude_options_never_fall_back_to_shared_console_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap = pytest.importorskip("unifi_mcp_shared.bootstrap")
    policy_gate = pytest.importorskip("unifi_core.policy_gate")
    monkeypatch.setattr(bootstrap, "_TRUSTED_VARS", None)
    password = tmp_path / "password"
    password.write_text("FAKE-file-password\n", encoding="utf-8")
    shared = tmp_path / "shared"
    shared.write_text("FAKE-shared-password", encoding="utf-8")
    # The gateway's shared settings, inherited by the server process.
    inherited = {"UNIFI_HOST": "192.0.2.1", "UNIFI_PASSWORD_FILE": str(shared), "UNIFI_USERNAME": "gateway-admin"}

    def resolve(values: dict[str, str]) -> None:
        for key in [k for k in os.environ if k.startswith("UNIFI_")]:
            monkeypatch.delenv(key)
        for key, value in {**inherited, **_claude_server_env("unifi-drive", values)}.items():
            monkeypatch.setenv(key, value)

    def config() -> dict:
        drive_bootstrap = pytest.importorskip("unifi_drive_mcp.bootstrap")
        return dict(drive_bootstrap.load_config().unifi)

    resolve({"host": "192.0.2.20", "username": "mcp", "password_file": str(password)})
    loaded = config()
    assert (loaded["host"], loaded["username"], loaded["password"]) == ("192.0.2.20", "mcp", "FAKE-file-password")
    checker = policy_gate.PolicyGateChecker("DRIVE")
    assert not any(checker.check("any_category", action) for action in ("create", "update", "delete"))
    assert policy_gate.resolve_permission_mode("DRIVE") == "confirm"

    resolve({})
    # Unset options leave the server in setup mode: the gateway's host and login never reach the NAS.
    loaded = config()
    assert not loaded["host"] and not loaded["username"] and not loaded["password"]

    resolve({"policy_update": True})
    assert checker.check("file_services", "update") and not checker.check("nfs_connections", "delete")


# Claude Code option -> server variable: the console login, TLS, the console's name and the registration mode only.
INNERSPACE_OPTIONS = {
    option: "UNIFI_INNERSPACE_" + option.upper()
    for option in (
        "host",
        "username",
        "password_file",
        "password_command",
        "password_ref",
        "password",
        "port",
        "verify_ssl",
        "ssl_fingerprint",
        "console_name",
        "console_identity",
    )
} | {
    # The server-level write gates and permission mode, as in the Access bundle.
    "policy_create": "UNIFI_POLICY_INNERSPACE_CREATE",
    "policy_update": "UNIFI_POLICY_INNERSPACE_UPDATE",
    "policy_delete": "UNIFI_POLICY_INNERSPACE_DELETE",
    "permission_mode": "UNIFI_INNERSPACE_TOOL_PERMISSION_MODE",
    "registration_mode": "UNIFI_TOOL_REGISTRATION_MODE",
    "onepassword_token": "UNIFI_ONEPASSWORD_TOKEN",
    "connect_on_first_use": "UNIFI_DEFER_CONTROLLER_INIT",
}


def test_innerspace_is_a_session_only_bundle() -> None:
    bundle = REPO_ROOT / "plugins/unifi-innerspace"
    claude = _load(bundle / CLAUDE_MANIFEST)
    codex = _load(bundle / ".codex-plugin/plugin.json")
    options = claude["userConfig"]
    assert set(options) == set(INNERSPACE_OPTIONS)
    assert [name for name, option in options.items() if option.get("sensitive")] == ["password", "onepassword_token"]
    # The console port, never the MCP server's own HTTP port.
    assert options["port"]["default"] == 443
    assert options["verify_ssl"]["default"] is False
    assert options["registration_mode"]["default"] == "lazy"
    # Writes are off and previewed until the user opts in.
    assert [options[f"policy_{action}"]["default"] for action in ("create", "update", "delete")] == [False] * 3
    assert options["permission_mode"]["default"] == "confirm"
    # The same two modes as the other server plugins; confirm stays the default.
    assert options["permission_mode"]["options"] == ["confirm", "bypass"]
    env = claude["mcpServers"]["unifi-innerspace"]["env"]
    assert env == {variable: f"${{user_config.{option}}}" for option, variable in INNERSPACE_OPTIONS.items()}
    assert claude["version"] == codex["version"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", claude["version"])
    pins = set()
    for filename in (".mcp.codex.json", ".claude-plugin/plugin.json"):
        server = _load(bundle / filename)["mcpServers"]["unifi-innerspace"]
        assert server["args"][:2] == ["--python-preference", "system"] and len(server["args"]) == 3
        assert re.fullmatch(r"unifi-innerspace-mcp\[onepassword\]==\d+\.\d+\.\d+", server["args"][2])
        pins.add(server["args"][2])
    assert len(pins) == 1
    access = _load(REPO_ROOT / "plugins/unifi-access/.mcp.codex.json")["mcpServers"]["unifi-access"]
    assert _load(bundle / ".mcp.codex.json")["mcpServers"]["unifi-innerspace"]["env_vars"] == access["env_vars"]
    # Session login only: no API key and no MCP HTTP port reaches any client.
    for filename in (".claude-plugin/plugin.json", ".codex-plugin/plugin.json", ".mcp.codex.json"):
        text = (bundle / filename).read_text(encoding="utf-8")
        for word in ("API_KEY", "api_key", "3005"):
            assert word not in text, (filename, word)
    assert sorted(p.name for p in (bundle / "skills").iterdir()) == [
        "unifi-innerspace",
        "unifi-innerspace-setup",
    ]
    for filename in (".mcp.json", "hooks.json", "README.md"):
        assert not (bundle / filename).exists()
    assert claude["icon"] == codex["interface"]["logo"] == codex["interface"]["composerIcon"] == "./assets/icon.png"
    assert (bundle / "assets/icon.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert claude["hooks"]["SessionStart"][0]["hooks"][0]["command"].endswith('claude-session-check.sh" innerspace')


@pytest.mark.parametrize("host", ["", "FAKE-SENTINEL-host"])
def test_innerspace_session_hook_prints_no_option_value(tmp_path: Path, host: str) -> None:
    hook = REPO_ROOT / "plugins/unifi-innerspace/scripts/claude-session-check.sh"
    options = _load(_claude_manifest(REPO_ROOT, "unifi-innerspace"))["userConfig"]
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "CLAUDE_PROJECT_DIR": str(tmp_path)}
    env.update({f"CLAUDE_PLUGIN_OPTION_{option.upper()}": f"FAKE-SENTINEL-{option}" for option in options})
    env.update({variable: f"FAKE-SENTINEL-env-{variable}" for variable in INNERSPACE_OPTIONS.values()})
    env["CLAUDE_PLUGIN_OPTION_HOST"] = host
    result = subprocess.run(
        ["sh", str(hook), "innerspace"], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0
    assert "FAKE-SENTINEL" not in result.stdout + result.stderr
    if host:
        assert result.stdout == ""
    else:
        notice = json.loads(result.stdout)
        assert "unifi-innerspace-setup" in notice["systemMessage"]
        assert "never an API key" in notice["hookSpecificOutput"]["additionalContext"]


def test_innerspace_claude_options_resolve_like_unset_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap = pytest.importorskip("unifi_mcp_shared.bootstrap")
    monkeypatch.setattr(bootstrap, "_TRUSTED_VARS", None)
    secret = tmp_path / "password"
    secret.write_text("FAKE-file-password\n", encoding="utf-8")
    logger = logging.getLogger("test")

    def resolve(values: dict[str, str]) -> None:
        for key in [k for k in os.environ if k.startswith("UNIFI_")]:
            monkeypatch.delenv(key)
        for key, value in _claude_server_env("unifi-innerspace", values).items():
            monkeypatch.setenv(key, value)

    resolve(dict(host="192.0.2.10", password_file=str(secret)))
    assert bootstrap.resolve_env("host", env_prefix="INNERSPACE", logger=logger) == "192.0.2.10"
    # The option's empty siblings are unset: no ambiguity with the file source.
    assert bootstrap.resolve_env("password", env_prefix="INNERSPACE", logger=logger) == "FAKE-file-password"
    assert bootstrap.resolve_env("port", env_prefix="INNERSPACE", logger=logger) == "443"
    assert bootstrap.resolve_env("ssl_fingerprint", env_prefix="INNERSPACE", logger=logger) is None
    assert bootstrap.validate_registration_mode(logger) == "lazy"

    resolve(dict(ssl_fingerprint="plugin-pin", registration_mode="eager"))
    assert bootstrap.resolve_env("ssl_fingerprint", env_prefix="INNERSPACE", logger=logger) == "plugin-pin"
    assert bootstrap.resolve_env("host", env_prefix="INNERSPACE", logger=logger) is None
    assert bootstrap.validate_registration_mode(logger) == "eager"
