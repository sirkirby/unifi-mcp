from __future__ import annotations

import ast
import dis
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "generate_api_action_catalog.py"
REPO_ROOT = SCRIPT_PATH.parents[1]


def _load_generator():
    spec = importlib.util.spec_from_file_location("generate_api_action_catalog", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_synthetic_repo(root: Path) -> None:
    manifest_path = root / "apps/network/src/unifi_network_mcp/tools_manifest.json"
    manifest_path.parent.mkdir(parents=True)
    manifest_path.write_text(
        json.dumps(
            {
                "count": 2,
                "module_map": {
                    "unifi_list_zebras": "unifi_network_mcp.tools.widgets",
                    "unifi_list_widgets": "unifi_network_mcp.tools.widgets",
                },
                "tools": [
                    {
                        "name": "unifi_list_zebras",
                        "permission_category": "widgets",
                        "annotations": {"readOnlyHint": True},
                        "schema": {
                            "input": {
                                "type": "object",
                                "properties": {
                                    "query": {"type": "string"},
                                    "confirm": {"type": "boolean"},
                                },
                                "required": ["query", "confirm"],
                            }
                        },
                    },
                    {
                        "name": "unifi_list_widgets",
                        "permission_category": "widgets",
                        "annotations": {"readOnlyHint": True},
                        "schema": {"input": {"type": "object", "properties": {}}},
                    },
                ],
            }
        )
    )
    source_path = root / "apps/network/src/unifi_network_mcp/tools/widgets.py"
    source_path.parent.mkdir(parents=True)
    source_path.write_text(
        """
from unifi_network_mcp.runtime import server, widget_manager

@server.tool(name="unifi_list_zebras")
async def list_zebras():
    return await widget_manager.get_zebras()

@server.tool(name="unifi_list_widgets")
async def list_widgets():
    return await widget_manager.get_widgets()
""".lstrip()
    )

    for product, package in (
        ("protect", "unifi_protect_mcp"),
        ("access", "unifi_access_mcp"),
        ("sitemanager", "unifi_sitemanager_mcp"),
        ("innerspace", "unifi_innerspace_mcp"),
        ("drive", "unifi_drive_mcp"),
    ):
        empty_manifest = root / f"apps/{product}/src/{package}/tools_manifest.json"
        empty_manifest.parent.mkdir(parents=True)
        empty_manifest.write_text(json.dumps({"count": 0, "module_map": {}, "tools": []}))

    account_path = root / "apps/api/src/unifi_api/services/sitemanager_managers.py"
    account_path.parent.mkdir(parents=True, exist_ok=True)
    account_path.write_text("def _build_sitemanager_managers(connection):\n    return {}\n")
    managers_path = root / "apps/api/src/unifi_api/services/managers.py"
    managers_path.parent.mkdir(parents=True, exist_ok=True)
    managers_path.write_text(
        """
def _build_network_managers():
    return {"widget_manager": lambda cm: object()}

def _build_protect_managers():
    return {}

def _build_access_managers():
    return {}

def _build_innerspace_managers():
    return {}

def _build_drive_managers():
    return {}
""".lstrip()
    )


def _manifest(root: Path, product: str = "network") -> tuple[Path, dict]:
    package = f"unifi_{product}_mcp"
    path = root / f"apps/{product}/src/{package}/tools_manifest.json"
    return path, json.loads(path.read_text())


def _replace_manifest(root: Path, transform) -> None:
    path, payload = _manifest(root)
    transform(payload)
    path.write_text(json.dumps(payload))


def test_manager_registry_of_a_product_after_sitemanager_is_read_from_managers_py(tmp_path: Path, monkeypatch) -> None:
    generator = _load_generator()
    _write_synthetic_repo(tmp_path)
    managers_path = tmp_path / "apps/api/src/unifi_api/services/managers.py"
    managers_path.write_text(
        managers_path.read_text()
        + '\ndef _build_widgets_managers():\n    return {"widget_manager": lambda cm: object()}\n'
    )
    monkeypatch.setattr(generator, "PRODUCTS", (*generator.PRODUCTS, ("widgets", "unifi_widgets_mcp")))

    managers = generator._manager_attributes(tmp_path)

    assert managers["widgets"] == {"widget_manager"}
    assert managers["sitemanager"] == set()


def test_render_catalog_is_deterministic_and_normalizes_reads(tmp_path: Path) -> None:
    generator = _load_generator()
    _write_synthetic_repo(tmp_path)

    first = generator.render_catalog(
        tmp_path,
        binding_overrides={},
        exclusions={},
    )
    second = generator.render_catalog(
        tmp_path,
        binding_overrides={},
        exclusions={},
    )

    assert first == second
    assert first.endswith("\n")
    assert not first.endswith("\n\n")
    payload = json.loads(first)
    assert payload == {
        "schema_version": 1,
        "generated_by": "scripts/generate_api_action_catalog.py",
        "actions": [
            {
                "name": "unifi_list_widgets",
                "product": "network",
                "category": "widgets",
                "permission_action": "read",
                "read_only_hint": True,
                "manager_attr": "widget_manager",
                "manager_method": "get_widgets",
                "auth_method": "local_only",
                "input_schema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "unifi_list_zebras",
                "product": "network",
                "category": "widgets",
                "permission_action": "read",
                "read_only_hint": True,
                "manager_attr": "widget_manager",
                "manager_method": "get_zebras",
                "auth_method": "local_only",
                "input_schema": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                    "additionalProperties": False,
                },
            },
        ],
        "excluded": [],
    }


def test_content_filter_update_override_wins_over_preview_read(tmp_path: Path) -> None:
    generator = _load_generator()
    _write_synthetic_repo(tmp_path)
    manifest_path, manifest = _manifest(tmp_path)
    manifest["tools"].append(
        {
            "name": "unifi_update_content_filter",
            "permission_category": "content_filter",
            "permission_action": "update",
            "risk": "none",
            "annotations": {"readOnlyHint": False},
            "schema": {
                "input": {
                    "type": "object",
                    "properties": {"filter_id": {"type": "string"}, "filter_data": {"type": "object"}},
                }
            },
        }
    )
    manifest["module_map"]["unifi_update_content_filter"] = "unifi_network_mcp.tools.widgets"
    manifest["count"] = len(manifest["tools"])
    manifest_path.write_text(json.dumps(manifest))
    source = tmp_path / "apps/network/src/unifi_network_mcp/tools/widgets.py"
    source.write_text(
        source.read_text().replace("server, widget_manager", "server, widget_manager, content_filter_manager")
        + '\n@server.tool(name="unifi_update_content_filter")\n'
        + "async def update_content_filter():\n"
        + '    await content_filter_manager.get_content_filter_by_id("cf")\n'
        + '    return await content_filter_manager.update_content_filter("cf", {})\n'
    )
    managers = tmp_path / "apps/api/src/unifi_api/services/managers.py"
    managers.write_text(
        managers.read_text().replace(
            '"widget_manager": lambda cm: object()',
            '"widget_manager": lambda cm: object(), "content_filter_manager": lambda cm: object()',
        )
    )

    discovered = generator._source_bindings(source, "unifi_network_mcp")
    assert discovered["unifi_update_content_filter"] == ("content_filter_manager", "get_content_filter_by_id")
    overrides, _, _ = generator._load_api_configuration(REPO_ROOT)
    override = overrides["unifi_update_content_filter"]
    assert (override.manager_attr, override.manager_method) == ("content_filter_manager", "update_content_filter")
    catalog = json.loads(
        generator.render_catalog(
            tmp_path,
            binding_overrides={"unifi_update_content_filter": overrides["unifi_update_content_filter"]},
            exclusions={},
        )
    )
    action = next(action for action in catalog["actions"] if action["name"] == "unifi_update_content_filter")
    assert (action["manager_attr"], action["manager_method"]) == ("content_filter_manager", "update_content_filter")


def test_generator_meta_tool_suffixes_match_shared_contract() -> None:
    generator = _load_generator()
    source = REPO_ROOT / "packages/unifi-mcp-shared/src/unifi_mcp_shared/meta_tools.py"
    tree = ast.parse(source.read_text(), filename=str(source))
    assignment = next(
        node
        for node in tree.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "META_TOOL_SUFFIXES"
    )

    assert tuple(ast.literal_eval(assignment.value)) == generator.META_TOOL_SUFFIXES
    assert "_get_support_bundle" in generator.META_TOOL_SUFFIXES


def test_generated_api_catalog_excludes_support_bundle_meta_tools() -> None:
    catalog = json.loads((REPO_ROOT / "apps/api/src/unifi_api/action_catalog.json").read_text())
    names = {tool["name"] for tool in catalog["actions"]}

    assert not names & {
        "unifi_get_support_bundle",
        "protect_get_support_bundle",
        "access_get_support_bundle",
    }


@pytest.mark.parametrize(
    ("permission_action", "read_only_hint", "expected"),
    [
        ("update", True, "conflicting safety metadata"),
        (None, False, "mutation permission_action"),
        ("launch", False, "mutation permission_action"),
        ("read", None, "readOnlyHint must be boolean"),
    ],
)
def test_invalid_safety_metadata_fails_closed(
    tmp_path: Path,
    permission_action: str | None,
    read_only_hint: bool | None,
    expected: str,
) -> None:
    generator = _load_generator()
    _write_synthetic_repo(tmp_path)

    def transform(payload: dict) -> None:
        tool = payload["tools"][0]
        if permission_action is None:
            tool.pop("permission_action", None)
        else:
            tool["permission_action"] = permission_action
        tool["annotations"]["readOnlyHint"] = read_only_hint

    _replace_manifest(tmp_path, transform)

    with pytest.raises(generator.CatalogGenerationError, match=expected):
        generator.render_catalog(tmp_path, binding_overrides={}, exclusions={})


def _as_write(tool: dict, **risk_fields) -> None:
    tool["permission_action"] = "delete"
    tool["annotations"]["readOnlyHint"] = False
    tool.update(risk_fields)


def test_writes_carry_risk_class_and_destructive_gate(tmp_path: Path) -> None:
    generator = _load_generator()
    _write_synthetic_repo(tmp_path)
    gate = ["UNIFI_POLICY_NETWORK_WIDGETS_DESTRUCTIVE", "UNIFI_POLICY_NETWORK_DESTRUCTIVE"]
    _replace_manifest(
        tmp_path, lambda payload: _as_write(payload["tools"][0], risk="erases_data", destructive_gate=gate)
    )

    actions = {
        action["name"]: action
        for action in json.loads(generator.render_catalog(tmp_path, binding_overrides={}, exclusions={}))["actions"]
    }

    assert actions["unifi_list_zebras"]["risk"] == "erases_data"
    assert actions["unifi_list_zebras"]["destructive_gate"] == gate
    assert "risk" not in actions["unifi_list_widgets"]
    assert "destructive_gate" not in actions["unifi_list_widgets"]


@pytest.mark.parametrize(
    ("risk_fields", "read", "expected"),
    [
        ({}, False, "write tool risk must be one of"),
        ({"risk": "spicy"}, False, "write tool risk must be one of"),
        ({"risk": "erases_data"}, False, "must name its destructive_gate"),
        ({"risk": "none", "destructive_gate": "UNIFI_POLICY_NETWORK_DESTRUCTIVE"}, False, "string array"),
        ({"risk": "reachability"}, True, "read tool cannot declare a risk class"),
    ],
)
def test_unclassified_or_malformed_risk_fails_closed(tmp_path: Path, risk_fields, read, expected) -> None:
    generator = _load_generator()
    _write_synthetic_repo(tmp_path)

    def transform(payload: dict) -> None:
        tool = payload["tools"][0]
        if read:
            tool.update(risk_fields)
        else:
            _as_write(tool, **risk_fields)

    _replace_manifest(tmp_path, transform)

    with pytest.raises(generator.CatalogGenerationError, match=expected):
        generator.render_catalog(tmp_path, binding_overrides={}, exclusions={})


def test_generator_risk_classes_match_core() -> None:
    from unifi_core.policy_gate import RISK_CLASSES

    assert _load_generator().RISK_CLASSES == RISK_CLASSES


def test_duplicate_action_names_across_products_fail(tmp_path: Path) -> None:
    generator = _load_generator()
    _write_synthetic_repo(tmp_path)
    network_path, network = _manifest(tmp_path)
    protect_path, protect = _manifest(tmp_path, "protect")
    protect["tools"] = [network["tools"][0]]
    protect["module_map"] = {
        network["tools"][0]["name"]: "unifi_protect_mcp.tools.widgets",
    }
    protect_path.write_text(json.dumps(protect))
    source = tmp_path / "apps/protect/src/unifi_protect_mcp/tools/widgets.py"
    source.parent.mkdir(parents=True)
    source.write_text(
        "from unifi_protect_mcp.runtime import server, widget_manager\n"
        '@server.tool(name="unifi_list_zebras")\n'
        "async def list_zebras():\n"
        "    return await widget_manager.get_zebras()\n"
    )
    managers = tmp_path / "apps/api/src/unifi_api/services/managers.py"
    managers.write_text(
        managers.read_text().replace(
            "def _build_protect_managers():\n    return {}",
            'def _build_protect_managers():\n    return {"widget_manager": lambda cm: object()}',
        )
    )

    with pytest.raises(generator.CatalogGenerationError, match="duplicate action name"):
        generator.render_catalog(tmp_path, binding_overrides={}, exclusions={})


def test_unbound_tool_requires_binding_or_exclusion(tmp_path: Path) -> None:
    generator = _load_generator()
    _write_synthetic_repo(tmp_path)
    source = tmp_path / "apps/network/src/unifi_network_mcp/tools/widgets.py"
    source.write_text(source.read_text().replace("return await widget_manager.get_zebras()", "return {'zebras': []}"))

    with pytest.raises(generator.CatalogGenerationError, match="no Core manager binding"):
        generator.render_catalog(tmp_path, binding_overrides={}, exclusions={})


@pytest.mark.parametrize(
    ("bindings", "exclusions", "expected"),
    [
        ({"unifi_missing": ("widget_manager", "get_widgets")}, {}, "source tool does not exist"),
        ({}, {"unifi_missing": ("network", "not an action")}, "source tool does not exist"),
        (
            {
                "unifi_list_widgets": type(
                    "Override", (), {"manager_attr": "widget_manager", "manager_method": "get_widgets", "reason": ""}
                )()
            },
            {},
            "reason must not be empty",
        ),
        ({}, {"unifi_list_widgets": ("network", "")}, "reason must not be empty"),
    ],
)
def test_stale_or_unexplained_declarations_fail(
    tmp_path: Path,
    bindings: dict,
    exclusions: dict,
    expected: str,
) -> None:
    generator = _load_generator()
    _write_synthetic_repo(tmp_path)

    with pytest.raises(generator.CatalogGenerationError, match=expected):
        generator.render_catalog(tmp_path, binding_overrides=bindings, exclusions=exclusions)


def test_unknown_manager_attribute_fails(tmp_path: Path) -> None:
    generator = _load_generator()
    _write_synthetic_repo(tmp_path)
    override = type(
        "Override",
        (),
        {"manager_attr": "missing_manager", "manager_method": "get_widgets", "reason": "explicit test"},
    )()

    with pytest.raises(generator.CatalogGenerationError, match="not registered by ManagerFactory"):
        generator.render_catalog(
            tmp_path,
            binding_overrides={"unifi_list_widgets": override},
            exclusions={},
        )


def test_check_mode_does_not_write_stale_output(tmp_path: Path) -> None:
    generator = _load_generator()
    _write_synthetic_repo(tmp_path)
    output = tmp_path / "catalog.json"
    output.write_text("stale\n")

    rendered = generator.render_catalog(tmp_path, binding_overrides={}, exclusions={})
    original_render = generator.render_catalog
    generator.render_catalog = lambda _root: rendered
    try:
        with pytest.raises(generator.CatalogGenerationError, match="catalog is stale"):
            generator.generate_catalog(tmp_path, output, check=True)
    finally:
        generator.render_catalog = original_render

    assert output.read_text() == "stale\n"


def test_repository_catalog_is_complete_with_documented_exclusions() -> None:
    generator = _load_generator()

    payload = json.loads(generator.render_catalog(REPO_ROOT))

    assert len(payload["actions"]) == 362
    assert [item["name"] for item in payload["excluded"]] == [
        "access_subscribe_events",
        "protect_get_incident_evidence",
        "protect_subscribe_events",
        "unifi_compare_firewall_snapshots",
        "unifi_create_traffic_route",
        "unifi_get_incident_evidence",
        "unifi_save_firewall_snapshot",
        "unifi_subscribe_events",
        "unifi_summarize_support_file",
    ]
    excluded_by_name = {item["name"]: item["reason"] for item in payload["excluded"]}
    assert "direct MCP stdio" in excluded_by_name["unifi_summarize_support_file"]
    assert "controller-payload" in excluded_by_name["unifi_create_traffic_route"]
    assert "incident-evidence routes" in excluded_by_name["unifi_get_incident_evidence"]
    assert "incident-evidence routes" in excluded_by_name["protect_get_incident_evidence"]
    for name in ("unifi_save_firewall_snapshot", "unifi_compare_firewall_snapshots"):
        assert "firewall snapshots through dedicated routes" in excluded_by_name[name]
    by_name = {item["name"]: item for item in payload["actions"]}
    assert (by_name["unifi_list_events"]["manager_attr"], by_name["unifi_list_events"]["manager_method"]) == (
        "event_manager",
        "get_events",
    )
    assert (by_name["unifi_list_alarms"]["manager_attr"], by_name["unifi_list_alarms"]["manager_method"]) == (
        "event_manager",
        "get_alarms",
    )
    assert by_name["unifi_recent_events"]["manager_method"] == "get_recent_from_buffer"
    assert by_name["unifi_get_event_types"]["manager_method"] == "get_event_types"
    assert by_name["unifi_archive_alarm"]["manager_method"] == "archive_alarm"
    assert by_name["unifi_archive_all_alarms"]["manager_method"] == "archive_all_alarms"
    assert (
        by_name["unifi_create_firewall_zone"]["manager_attr"],
        by_name["unifi_create_firewall_zone"]["manager_method"],
    ) == (
        "firewall_manager",
        "create_firewall_zone",
    )
    assert by_name["unifi_delete_firewall_zone"]["manager_method"] == "delete_firewall_zone"


def test_repository_catalog_bindings_resolve_to_core_manager_methods() -> None:
    """Keep generated dispatch bindings synchronized with the Core bridge."""
    generator = _load_generator()
    payload = json.loads(generator.render_catalog(REPO_ROOT))

    from unifi_api.services.managers import _PRODUCT_BUILDERS

    manager_types: dict[tuple[str, str], type] = {}
    for product, factory in _PRODUCT_BUILDERS.items():
        for manager_attr, builder in factory().items():
            closure = dict(zip(builder.__code__.co_freevars, builder.__closure__ or (), strict=True))
            target_name = next(
                instruction.argval
                for instruction in dis.get_instructions(builder)
                if instruction.opname == "LOAD_DEREF" and instruction.argval in closure
            )
            manager_types[(product, manager_attr)] = closure[target_name].cell_contents

    from unifi_api.services.sitemanager_managers import _build_sitemanager_managers

    manager_types.update(
        {("sitemanager", attr): type(manager) for attr, manager in _build_sitemanager_managers(object()).items()}
    )

    missing = [
        f"{action['name']} -> {action['product']}.{action['manager_attr']}.{action['manager_method']}"
        for action in payload["actions"]
        if not hasattr(
            manager_types[(action["product"], action["manager_attr"])],
            action["manager_method"],
        )
    ]

    assert missing == []


def test_makefile_generates_catalog_after_product_manifests_and_checks_drift() -> None:
    manifest = subprocess.run(
        ["make", "-n", "manifest"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    commands = [
        "make -C apps/network manifest",
        "make -C apps/protect manifest",
        "make -C apps/access manifest",
        "make -C apps/sitemanager manifest",
        "make -C apps/innerspace manifest",
        "make -C apps/drive manifest",
        "scripts/generate_api_action_catalog.py",
        "make skill-references",
        "make server-manifests",
    ]
    positions = [manifest.index(command) for command in commands]
    assert positions == sorted(positions)

    check_generated = subprocess.run(
        ["make", "-n", "check-generated"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "scripts/generate_api_action_catalog.py --check" in check_generated

    pre_commit = subprocess.run(
        ["make", "-n", "-j4", "pre-commit"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    stages = [
        "make format",
        "make generate",
        "make lint",
        "make test",
        "make check-generated",
        "make worker-typecheck",
    ]
    stage_positions = [pre_commit.index(stage) for stage in stages]
    assert stage_positions == sorted(stage_positions)


def _write_cloud_tool(root, **changes):
    package = root / "apps/sitemanager/src/unifi_sitemanager_mcp"
    tool = {
        "name": "sitemanager_get_isp_metrics",
        "annotations": {"readOnlyHint": True},
        "permission_action": "read",
        "auth_method": "api_key_only",
        "permission_category": "isp_metrics",
        "schema": {
            "input": {
                "type": "object",
                "properties": {"metric_type": {"type": "string"}, "period_limit": {"type": "integer"}},
            }
        },
    }
    tool.update(changes)
    (package / "tools_manifest.json").write_text(
        json.dumps({"tools": [tool], "module_map": {tool["name"]: "unifi_sitemanager_mcp.tools.metrics"}})
    )
    source = package / "tools/metrics.py"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "from unifi_sitemanager_mcp.runtime import server, isp_metrics_manager\n"
        '@server.tool(name="sitemanager_get_isp_metrics")\n'
        'async def metrics():\n    return await isp_metrics_manager.get_metrics("1h")\n'
    )
    (root / "apps/api/src/unifi_api/services/sitemanager_managers.py").write_text(
        'def _build_sitemanager_managers(connection):\n    return {"isp_metrics_manager": object()}\n'
    )


def test_synthetic_account_catalog_is_additive_and_deterministic(tmp_path):
    generator = _load_generator()
    _write_synthetic_repo(tmp_path)
    before = json.loads(generator.render_catalog(tmp_path, binding_overrides={}, exclusions={}))
    _write_cloud_tool(tmp_path)
    rendered = generator.render_catalog(tmp_path, binding_overrides={}, exclusions={})
    assert rendered == generator.render_catalog(tmp_path, binding_overrides={}, exclusions={})
    payload = json.loads(rendered)
    assert len(payload["actions"]) == 3
    assert [item for item in payload["actions"] if item["product"] != "sitemanager"] == before["actions"]
    cloud = next(item for item in payload["actions"] if item["product"] == "sitemanager")
    assert cloud["connection_kind"] == "sitemanager_account"
    assert (cloud["manager_attr"], cloud["manager_method"]) == ("isp_metrics_manager", "get_metrics")
    assert cloud["permission_action"] == "read" and cloud["read_only_hint"] is True
    assert cloud["auth_method"] == "api_key_only"


@pytest.mark.parametrize(
    "change",
    [
        {"auth_method": "either"},
        {"auth_method": None},
        {"connection_kind": "controller"},
        {"permission_action": "update", "annotations": {"readOnlyHint": False}},
    ],
)
def test_synthetic_account_rejects_unsafe_metadata(tmp_path, change):
    generator = _load_generator()
    _write_synthetic_repo(tmp_path)
    _write_cloud_tool(tmp_path, **change)
    with pytest.raises(generator.CatalogGenerationError):
        generator.render_catalog(tmp_path, binding_overrides={}, exclusions={})


def test_account_optional_metric_interval_needs_explicit_default_translator(tmp_path, monkeypatch):
    from unifi_api.services.dispatch_overrides import DISPATCH_ARG_TRANSLATORS

    generator = _load_generator()
    _write_synthetic_repo(tmp_path)
    for product in ("network", "protect", "access", "innerspace", "drive"):
        path, _ = _manifest(tmp_path, product)
        path.write_text(json.dumps({"tools": [], "module_map": {}}))
    _write_cloud_tool(tmp_path)
    monkeypatch.setattr(generator, "_load_api_configuration", lambda _: ({}, {}, {}))
    with pytest.raises(generator.CatalogGenerationError, match="missing=.*metric_type"):
        generator.render_catalog(tmp_path)
    spec = DISPATCH_ARG_TRANSLATORS["sitemanager_get_isp_metrics"]
    monkeypatch.setattr(generator, "_load_api_configuration", lambda _: ({}, {}, {"sitemanager_get_isp_metrics": spec}))
    payload = json.loads(generator.render_catalog(tmp_path))
    assert len(payload["actions"]) == 1
    assert spec({}) == ((), {"metric_type": "1h", "period_limit": 12})


def test_all_nine_cloud_methods_are_generated():
    payload = json.loads(_load_generator().render_catalog(REPO_ROOT))
    cloud = {
        item["name"]: (item["manager_attr"], item["manager_method"])
        for item in payload["actions"]
        if item["product"] == "sitemanager"
    }
    assert cloud == {
        "sitemanager_list_hosts": ("inventory_manager", "list_hosts"),
        "sitemanager_get_host": ("inventory_manager", "get_host"),
        "sitemanager_list_sites": ("inventory_manager", "list_sites"),
        "sitemanager_list_devices": ("inventory_manager", "list_devices"),
        "sitemanager_get_isp_metrics": ("isp_metrics_manager", "get_metrics"),
        "sitemanager_query_isp_metrics": ("isp_metrics_manager", "query_metrics"),
        "sitemanager_list_sdwan_configs": ("sdwan_manager", "list_configs"),
        "sitemanager_get_sdwan_config": ("sdwan_manager", "get_config"),
        "sitemanager_get_sdwan_config_status": ("sdwan_manager", "get_config_status"),
    }


def test_every_innerspace_catalog_category_is_a_policy_gate_category():
    """The API applies UNIFI_POLICY_INNERSPACE_* gates to catalog categories as they are, so each must be a key
    of the MCP server's category map, or a gate the server honours would not reach the API action."""
    from unifi_innerspace_mcp.categories import INNERSPACE_CATEGORY_MAP

    catalog = json.loads((REPO_ROOT / "apps/api/src/unifi_api/action_catalog.json").read_text())
    categories = {entry["category"] for entry in catalog["actions"] if entry["product"] == "innerspace"}

    assert categories
    assert categories <= set(INNERSPACE_CATEGORY_MAP)
    # The API reads UNIFI_POLICY_INNERSPACE_<category>_* by the catalog category itself, so the server must too.
    assert all(INNERSPACE_CATEGORY_MAP[category] == category for category in categories)
