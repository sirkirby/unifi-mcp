"""Validate shipped workflows against product manifests and the worker's timeline definition.

Call examples use Python-style keyword arguments or lists of call dictionaries.
Payload fields are distinct from top-level tool parameters. Prose parameter names
use an explicit ``tool`` with ``parameter=value`` phrase.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest
from unifi_mcp_shared.tool_effect import EFFECTS, tool_effect

ROOT = Path(__file__).resolve().parents[1]
if "plugin_tool_refs" not in sys.modules:
    sys.path.insert(0, str(ROOT / "scripts"))
    _spec = importlib.util.spec_from_file_location("plugin_tool_refs", ROOT / "scripts/plugin_tool_refs.py")
    sys.modules[_spec.name] = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(sys.modules[_spec.name])
refs = sys.modules["plugin_tool_refs"]
TOOL = r"(?:unifi|protect|access|sitemanager|drive|innerspace)_[a-z][a-z0-9_]+"
# These are event/response field names and contract values, not tools (including in generated prose).
DATA_NAMES = {"access_denied", "access_granted", "access_end", "access_denial", "protect_camera_id"}
SERVERS = {"network", "protect", "access", "sitemanager", "drive", "innerspace", "worker"}
TIMELINE_TOOL = "apps/worker/worker/src/location-timeline-tool.json"


def catalog(*, pinned: bool = True) -> dict[str, tuple[str, dict, str | None]]:
    """Each tool's product, input schema and effect, from the releases plugins pin or, unpinned, the workspace.

    A server's general tools have no effect of their own.
    """
    result = {}
    # Plugin skills call the server release their plugin pins; repository docs describe the workspace server.
    for product in ("network", "protect", "access", "sitemanager", "drive", "innerspace"):
        manifest = (
            refs.pinned_manifest(ROOT, product)[1]
            if pinned
            else json.loads((ROOT / refs.manifest_path(product)).read_text(encoding="utf-8"))
        )
        for tool in manifest["tools"]:
            effect = None
            if tool["name"] in manifest["module_map"]:
                effect = tool_effect(tool.get("annotations"), tool.get("permission_action"), tool.get("risk"))
            result[tool["name"]] = (product, tool["schema"]["input"], effect)
        # Registered by the shared package with a 1Password token only, so no manifest lists it.
        prefix = "unifi" if product == "network" else product
        result[f"{prefix}_{refs.VAULT_LIST}"] = (product, {"properties": {"item": {"type": "string"}}}, "read")
    # The cloud worker serves this definition; skills reach it through a connected relay.
    timeline = json.loads((ROOT / TIMELINE_TOOL).read_text(encoding="utf-8"))
    result[timeline["name"]] = ("worker", timeline["inputSchema"], "read")
    return result


def skills() -> list[Path]:
    return sorted(p for p in (ROOT / "plugins").glob("*/skills/*/SKILL.md") if not p.parent.name.endswith("-setup"))


def check_parameters(name: str, keys: set[str], tools: dict) -> list[str]:
    if name not in tools:
        return [f"unknown tool: {name}"]
    unknown = keys - tools[name][1].get("properties", {}).keys()
    return [f"{name}: unknown parameter {key}" for key in sorted(unknown)]


def check_effect(dispatcher: str, runs: str, name: str, tools: dict) -> list[str]:
    """An example must send a tool through the dispatcher that runs it; the others refuse it."""
    if runs not in EFFECTS or name not in tools:
        return []
    product, _, effect = tools[name]
    if effect == runs and product == tools[dispatcher][0]:
        return []
    return [f"{dispatcher}: does not run {name}, a {product} {effect or 'general'} tool"]


# The server adds these to a tool's schema when it needs them; the manifest is generated without them.
RUNTIME_ARGUMENTS = {"console", "preview_token"}


def check_arguments(name: str, arguments: ast.expr | None, tools: dict) -> list[str]:
    if not isinstance(arguments, ast.Dict):
        return []
    keys = {k.value for k in arguments.keys if isinstance(k, ast.Constant)}
    return check_parameters(name, keys - RUNTIME_ARGUMENTS, tools)


def reference_errors(text: str, tools: dict) -> list[str]:
    errors = [
        f"unknown tool: {name}" for name in sorted(set(re.findall(rf"\b{TOOL}\b", text)) - tools.keys() - DATA_NAMES)
    ]
    # Balanced call extraction supports multiline and nested dict/list payloads.
    for match in re.finditer(rf"\b({TOOL})\(", text):
        start = match.end()
        depth, quote, escaped = 1, None, False
        end = start
        for end in range(start, len(text)):
            char = text[end]
            if quote:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == quote:
                    quote = None
            elif char in "\"'":
                quote = char
            elif char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    break
        if depth:
            errors.append(f"unclosed call: {match[1]}")
            continue
        example = text[match.start() : end + 1].replace("…", "...")
        try:
            call = ast.parse(example, mode="eval").body
        except SyntaxError:
            errors.append(f"unparseable call: {example}")
            continue
        errors.extend(check_parameters(match[1], {kw.arg for kw in call.keywords if kw.arg}, tools))
        runs = match[1].partition("_")[2]
        if runs in EFFECTS and call.args:
            errors.append(f"{match[1]}: use named parameters")
        given = {kw.arg: kw.value for kw in call.keywords}
        named = given.get("tool")
        if isinstance(named, ast.Constant) and runs in EFFECTS:
            errors.extend(check_effect(match[1], runs, named.value, tools))
            errors.extend(check_arguments(named.value, given.get("arguments"), tools))
        for node in ast.walk(call):
            if not isinstance(node, ast.Dict):
                continue
            pairs = {k.value: v for k, v in zip(node.keys, node.values, strict=True) if isinstance(k, ast.Constant)}
            tool = pairs.get("tool")
            if not isinstance(tool, ast.Constant) or not isinstance(tool.value, str):
                continue
            errors.extend(f"{tool.value}: unknown call key {key}" for key in pairs.keys() - {"tool", "arguments"})
            errors.extend(check_effect(match[1], runs, tool.value, tools))
            errors.extend(check_arguments(tool.value, pairs.get("arguments"), tools))
    # Inline prose examples, e.g. `protect_get_snapshot` with `include_image=true`.
    for match in re.finditer(rf"`({TOOL})` with `([a-z][a-z0-9_]*)=", text):
        errors.extend(check_parameters(match[1], {match[2]}, tools))
    return errors


def structure_errors(text: str) -> list[str]:
    errors = []
    dependencies = re.search(r"^## Dependencies\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    dependency_text = dependencies[1] if dependencies else ""
    for label in ("Requires", "Optional"):
        match = re.search(rf"^{label}: (.+)$", dependency_text, re.MULTILINE)
        if not match:
            errors.append(f"missing {label} declaration")
        elif set(match[1].split(", ")) - SERVERS - {"none"}:
            errors.append(f"invalid {label} declaration")
    for section in ("Dependencies", "Coverage and Limitations"):
        if not re.search(rf"^## {section}$", text, re.MULTILINE):
            errors.append(f"missing {section} section")
    # Keep server requirements in one place rather than competing legacy sections.
    for match in re.finditer(
        r"^#{1,6} (Requirements|Prerequisites|Required MCP Servers?)\s*$", text, re.MULTILINE | re.IGNORECASE
    ):
        errors.append(f"legacy dependency section: {match[1]}")
    return errors


# Without the worker a real client said so and then read the controllers through `*_execute` unasked.
WORKER_SKILL_RULES = (
    "stop with no tool call at all",
    "make none until the user agrees",
    "Never run a tool through a general tool (`*_read`, `*_change`, `*_disrupt`, or the older `*_execute` and "
    "`*_batch`), even for a lookup",
    "Identifiers come from the user.",
    "make it only after the user says yes",
)


def worker_skill_errors(text: str) -> list[str]:
    """A skill that calls the worker's timeline requires it, says so plainly and never asks it for Access."""
    if not re.search(r"\bunifi_location_timeline\(", text):
        return []
    errors = []
    requires = re.search(r"^Requires: (.+)$", text, re.MULTILINE)
    if not requires or "worker" not in requires[1].split(", "):
        errors.append("timeline skill must require worker")
    if "This skill needs the cloud worker." not in text:
        errors.append("timeline skill must say it needs the cloud worker")
    # The worker reports Access as unsupported; Access comes from its own read.
    if any("access" in products for products in re.findall(r"\bproducts=\[([^\]]*)\]", text)):
        errors.append("timeline skill must not request Access from the timeline")
    flat = " ".join(text.split())
    errors.extend(f"missing timeline skill rule: {rule}" for rule in WORKER_SKILL_RULES if rule not in flat)
    return errors


TIMELINE_SKILLS = [p for p in skills() if re.search(r"\bunifi_location_timeline\(", p.read_text())]


@pytest.mark.parametrize("path", TIMELINE_SKILLS, ids=lambda p: p.parent.name)
def test_timeline_skills_need_the_worker_and_read_access_separately(path: Path) -> None:
    assert not worker_skill_errors(path.read_text()), worker_skill_errors(path.read_text())


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        ("Requires: worker", "Requires: network", "must require worker"),
        ("This skill needs the cloud worker.", "", "must say it needs the cloud worker"),
        ("device_macs=[", 'products=["network", "access"], device_macs=[', "must not request Access"),
    ],
)
def test_timeline_skill_mutations_are_rejected(old: str, new: str, expected: str) -> None:
    text = (ROOT / "plugins/unifi-intelligence/skills/security-patrol/SKILL.md").read_text()
    assert old in text
    assert any(expected in error for error in worker_skill_errors(text.replace(old, new, 1)))


@pytest.mark.parametrize("path", TIMELINE_SKILLS, ids=lambda p: p.parent.name)
@pytest.mark.parametrize("rule", WORKER_SKILL_RULES, ids=lambda rule: rule[:30])
def test_dropping_a_timeline_skill_rule_is_rejected(path: Path, rule: str) -> None:
    text = path.read_text()
    # Remove every occurrence, however the skill wraps its lines.
    mutated = re.sub(r"\s+".join(map(re.escape, rule.split())), "", text)
    assert mutated != text
    assert f"missing timeline skill rule: {rule}" in worker_skill_errors(mutated)


# In lazy mode no directly listed read-only tool lists devices, cameras or doors; a real client offered such a
# listing and, when the user accepted, reached for a non-read-only `*_load_tools`.
INTELLIGENCE_SKILLS = sorted((ROOT / "plugins/unifi-intelligence/skills").glob("*/SKILL.md"))
OFFER_RULES = (
    "Offer only reads the directly listed read-only tools can make",
    "Never offer to list devices, cameras, access points or doors, and never reach for `*_load_tools` or "
    "a general tool.",
    "When an identifier is missing, ask the user for it: they can find it in the UniFi app, or by running the "
    "product's own list tool in eager mode.",
)
LISTING_TOOL = re.compile(
    r"\b(?:unifi|protect|access|sitemanager|drive|innerspace)_(?:list_(?:devices|clients|cameras|doors|users|visitors)|load_tools)\b"
)
# These workflows call each lookup by its own name, so a client shows the user what is read.
GENERAL_TOOL = re.compile(
    r"\b(?:unifi|protect|access|sitemanager|drive|innerspace)_(?:read|change|disrupt|execute|batch(?:_status|_cancel)?)\b"
)
LISTING_OFFER = re.compile(r"\b(?:offer|offers|I can|let me|show)\b[^.]{0,60}\blist\b", re.IGNORECASE)


def offer_errors(text: str) -> list[str]:
    """Offers name only reads directly listed read-only tools can make; a missing identifier is asked for."""
    flat = " ".join(text.split())
    errors = [f"missing offer rule: {rule}" for rule in OFFER_RULES if rule not in flat]
    errors.extend(f"names a listing or loader tool: {name}" for name in sorted(set(LISTING_TOOL.findall(text))))
    errors.extend(f"names a general tool: {name}" for name in sorted(set(GENERAL_TOOL.findall(text))))
    # The rules themselves say what never to offer; any other sentence must not offer a listing.
    for sentence in re.split(r"(?<=[.!?])\s+", flat):
        if "never" not in sentence.lower() and LISTING_OFFER.search(sentence):
            errors.append(f"offers a listing: {sentence[:80]}")
    return errors


@pytest.mark.parametrize("path", INTELLIGENCE_SKILLS, ids=lambda p: p.parent.name)
def test_skills_offer_only_reads_they_can_make(path: Path) -> None:
    assert not offer_errors(path.read_text()), offer_errors(path.read_text())


@pytest.mark.parametrize("path", INTELLIGENCE_SKILLS, ids=lambda p: p.parent.name)
@pytest.mark.parametrize(
    ("addition", "expected"),
    [
        ("\nIf the camera ID is missing, offer to list the user's cameras.\n", "offers a listing"),
        ("\nLet me list your access points so you can choose one.\n", "offers a listing"),
        ("\nI can list the devices on this site for you.\n", "offers a listing"),
        ("\nLoad the camera tools with `protect_load_tools` first.\n", "names a listing or loader tool"),
        ('\nCall `unifi_read(tool="unifi_get_client_details")`.\n', "names a general tool"),
        ("\nLook it up with `protect_execute`.\n", "names a general tool"),
        ('\nShow candidates from `unifi_list_devices(search="door")`.\n', "names a listing or loader tool"),
    ],
)
def test_listing_offers_are_rejected(path: Path, addition: str, expected: str) -> None:
    assert any(expected in error for error in offer_errors(path.read_text() + addition))


@pytest.mark.parametrize("path", INTELLIGENCE_SKILLS, ids=lambda p: p.parent.name)
@pytest.mark.parametrize("rule", OFFER_RULES, ids=lambda rule: rule[:30])
def test_dropping_an_offer_rule_is_rejected(path: Path, rule: str) -> None:
    text = path.read_text()
    mutated = re.sub(r"\s+".join(map(re.escape, rule.split())), "", text)
    assert mutated != text
    assert f"missing offer rule: {rule}" in offer_errors(mutated)


@pytest.mark.parametrize("path", skills(), ids=lambda p: p.parent.name)
def test_shipped_skill_contract(path: Path) -> None:
    tools = catalog()
    text = path.read_text()
    assert not structure_errors(text), structure_errors(text)
    declared = set(re.findall(r"^(?:Requires|Optional): (.+)$", text, re.MULTILINE)[0].split(", "))
    declared.update(re.findall(r"^(?:Requires|Optional): (.+)$", text, re.MULTILINE)[1].split(", "))
    for source in [path, *sorted((path.parent / "references").glob("*"))]:
        if source.suffix not in (".md", ".yaml"):
            continue
        content = source.read_text()
        assert not reference_errors(content, tools), f"{source}: {reference_errors(content, tools)}"
        used = {tools[n][0] for n in re.findall(rf"\b{TOOL}\b", content) if n in tools}
        assert used <= declared, f"{source}: undeclared servers {used - declared}"


@pytest.mark.parametrize(
    ("example", "expected"),
    [
        ("`unifi_nonexistent_tool()`", "unknown tool"),
        ('`unifi_list_devices(nonexistent_parameter="x")`', "unknown parameter"),
        (
            'unifi_read(calls=[{"tool": "unifi_list_devices", "arguments": {"nonexistent_parameter": 1}}])',
            "unknown parameter",
        ),
        ('unifi_read(calls=[{"tool": "unifi_list_devices", "args": {}}])', "unknown call key"),
        ("`unifi_list_devices` with `nonexistent_parameter=true`", "unknown parameter"),
        ('access_read(calls=[{"tool": "access_lock_door", "arguments": {"door_id": "x"}}])', "does not run"),
        ('access_change(tool="access_lock_door", arguments={"door_id": "x"})', "does not run"),
        ('access_read(tool="unifi_list_devices")', "does not run"),
        ('unifi_read(tool="unifi_get_support_bundle")', "does not run"),
        ('access_disrupt(tool="access_lock_door", arguments={"door_id_typo": "x"})', "unknown parameter"),
    ],
)
def test_reference_mutations_are_rejected(example: str, expected: str) -> None:
    assert any(expected in error for error in reference_errors(example, catalog()))


@pytest.mark.parametrize("section", ["Coverage and Limitations", "Dependencies"])
def test_missing_section_is_rejected(section: str) -> None:
    text = skills()[0].read_text().replace(f"## {section}\n", "")
    assert f"missing {section} section" in structure_errors(text)


def test_missing_dependency_declaration_is_rejected() -> None:
    text = re.sub(r"^Requires:.*\n", "", skills()[0].read_text(), flags=re.MULTILINE)
    assert "missing Requires declaration" in structure_errors(text)


@pytest.mark.parametrize("scenario", ["Unavailable source", "Partial coverage", "Capped query"])
def test_incomplete_report_examples_are_present(scenario: str) -> None:
    path = ROOT / "plugins/unifi-protect/skills/security-digest/SKILL.md"
    text = path.read_text().split(f"### {scenario}\n", 1)[1].split("\n### ", 1)[0]
    for section in ("Coverage and Limitations", "Observations", "Hypotheses", "Identity"):
        assert f"**{section}:**" in text
    assert not re.search(r"all.clear|complete coverage|nothing to worry about", text, re.IGNORECASE)
    if scenario == "Capped query":
        assert "50/50" in text and "20/20" in text and "completeness unknown" in text


def test_documented_timeline_signature() -> None:
    text = (ROOT / "docs/cross-product.md").read_text()
    tools = catalog(pinned=False)
    assert not reference_errors(text, tools)
    accepted = tools["unifi_location_timeline"][1]["properties"].keys()
    section = text.split("## The Location Timeline Tool\n", 1)[1].split("\n## ", 1)[0]
    parameters = section.split("Parameters:\n", 1)[1].split("\n\n", 1)[0]
    assert accepted <= set(re.findall(r"`([a-z_]+)`", parameters)), "undocumented timeline parameters"
    example = json.loads(section.split("```json\n", 1)[1].split("```", 1)[0])
    assert example.keys() <= accepted


@pytest.mark.parametrize("heading", ["Requirements", "Prerequisites", "Required MCP Server"])
def test_legacy_requirement_section_is_rejected(heading: str) -> None:
    text = skills()[0].read_text() + f"\n## {heading}\n\n- Network only; relay is optional.\n"
    assert f"legacy dependency section: {heading}" in structure_errors(text)


def test_sitemanager_skill_preserves_cloud_scope_and_bounds() -> None:
    root = ROOT / "plugins/unifi-sitemanager/skills"
    main = (root / "unifi-sitemanager/SKILL.md").read_text()
    setup = " ".join((root / "unifi-sitemanager-setup/SKILL.md").read_text().split())
    for phrase in (
        "whole account",
        "api.ui.com",
        "read-only",
        "no writes",
        "next_cursor",
        "period_limit",
        "30 days",
        "Site Manager tool family",
        "not interchangeable",
    ):
        assert phrase in main
    for phrase in (
        "UNIFI_SITEMANAGER_API_KEY_FILE",
        "UNIFI_SITEMANAGER_API_KEY_COMMAND",
        "keychain",
        "stdin",
        "sitemanager.env",
        "no MCP client entry",
        "Never reuse",
        "not yet measured",
    ):
        assert phrase in setup
    assert "sitemanager_tool_index" in main
    # The reference documents the release the plugin pins, not the workspace server.
    manifest = refs.pinned_manifest(ROOT, "sitemanager")[1]
    names = {tool["name"] for tool in manifest["tools"]}
    reference = (root / "unifi-sitemanager/references/sitemanager-tools.md").read_text()
    assert len(manifest["module_map"]) == 9
    assert names == set(re.findall(r"\bsitemanager_[a-z_]+\b", reference))
    assert not reference_errors(setup, catalog())


def test_drive_skill_keeps_the_nas_boundary_and_write_caveats() -> None:
    root = ROOT / "plugins/unifi-drive/skills"
    main = " ".join((root / "unifi-drive/SKILL.md").read_text().split())
    setup = " ".join((root / "unifi-drive-setup/SKILL.md").read_text().split())
    for phrase in (
        "separate UniFi OS console",
        "Drive has no startup login",
        "`confirm=true`",
        "turning SMB off also stops Time Machine",
        "A personal drive is refused",
        "Drive tool family",
        "support-bundle tool",
    ):
        assert phrase in main
    for phrase in (
        "UNIFI_DRIVE_PASSWORD_FILE",
        "UNIFI_DRIVE_PASSWORD_COMMAND",
        "keychain",
        "stdin",
        "drive.env",
        "no MCP client entry",
        "not the gateway",
        "Drive has no startup login",
        "turning SMB off also stops Time Machine",
        "not yet measured",
    ):
        assert phrase in setup
    # The reference documents the release the plugin pins, not the workspace server.
    manifest = refs.pinned_manifest(ROOT, "drive")[1]
    names = {tool["name"] for tool in manifest["tools"]}
    reference = (root / "unifi-drive/references/drive-tools.md").read_text()
    assert len(manifest["module_map"]) == refs.tool_count(manifest, "drive")
    assert names == set(re.findall(r"\bdrive_[a-z_]+\b", reference))
    assert not reference_errors(setup, catalog())


INNERSPACE_SKILLS = ROOT / "plugins/unifi-innerspace/skills"


def test_innerspace_skills_keep_the_session_boundary_and_previews() -> None:
    main = " ".join((INNERSPACE_SKILLS / "unifi-innerspace/SKILL.md").read_text().split())
    setup_text = (INNERSPACE_SKILLS / "unifi-innerspace-setup/SKILL.md").read_text()
    setup = " ".join(setup_text.split())
    for phrase in (
        "login session",
        "never uses an API key",
        "InnerSpace tool family",
        "do not translate between them",
        "`errors.api.access`",
        "comes only from `innerspace_get_status`",
        "innerspace://plans/{plan_id}/image",
        "`confirm=True` only after the user agrees",
        "read before retrying",
        "not installed or not running",
        "not that coverage changed",
    ):
        assert phrase in main, phrase
    for phrase in (
        "UNIFI_INNERSPACE_PASSWORD_FILE",
        "UNIFI_INNERSPACE_PASSWORD_COMMAND",
        "UNIFI_INNERSPACE_SSL_FINGERPRINT",
        "can read the password",
        "keychain",
        "innerspace.env",
        "It never uses an API key",
        "Never reuse or offer a console API key",
        "Port 3005 is the MCP server's own HTTP port",
        "do not print a password command",
        "There is no earlier InnerSpace setup to migrate",
        "not yet measured",
    ):
        assert phrase in setup, phrase
    # The certificate is pinned before any password is entered.
    assert setup_text.index("## Step 2: Certificate Fingerprint") < setup_text.index("## Step 3: Console Login")
    assert "UNIFI_INNERSPACE_API_KEY" not in setup_text
    # Writes are off unless the user opts in, as in the Access bundle, and previews stay on.
    for phrase in (
        "UNIFI_POLICY_INNERSPACE_CREATE",
        "UNIFI_POLICY_INNERSPACE_UPDATE",
        "UNIFI_POLICY_INNERSPACE_DELETE",
        "UNIFI_INNERSPACE_TOOL_PERMISSION_MODE=confirm",
        "Setup also accepts `bypass`",
        "key by key",
    ):
        assert phrase in setup, phrase


def test_innerspace_reference_lists_the_pinned_release() -> None:
    # The reference documents the release the plugin pins, not the workspace server.
    manifest = refs.pinned_manifest(ROOT, "innerspace")[1]
    names = {tool["name"] for tool in manifest["tools"]}
    reference = (INNERSPACE_SKILLS / "unifi-innerspace/references/innerspace-tools.md").read_text()
    assert names == set(re.findall(r"\binnerspace_[a-z_]+\b", reference))
    setup = (INNERSPACE_SKILLS / "unifi-innerspace-setup/SKILL.md").read_text()
    assert not reference_errors(setup, catalog())
