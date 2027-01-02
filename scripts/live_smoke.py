#!/usr/bin/env python3
"""Live UniFi MCP smoke harness.

The harness intentionally exercises the public MCP tool layer instead of
manager internals. It defaults to conservative behavior:

* read-only tools are run when required arguments can be discovered
* mutating tools are previewed with ``confirm=False``
* only named lifecycle scenarios use ``confirm=True``
* risky physical/destructive operations are reported as pending approval
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import answer_checks
from dotenv import load_dotenv
from mcp.types import CallToolResult
from unifi_mcp_shared.meta_tools import is_meta_tool

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ACTION_CATALOG = REPO_ROOT / "apps/api/src/unifi_api/action_catalog.json"
RUN_PREFIX = "codex-smoke"
# Drive write tools whose preview arguments come from Drive reads.
DRIVE_PREVIEW_TOOLS = frozenset(
    {"drive_set_file_service", "drive_add_nfs_connection", "drive_update_nfs_connection", "drive_create_shared_drive"}
)
# A shared drive name the safe phase previews and never creates (Drive refuses "-" in drive names).
DRIVE_SMOKE_SHARED_DRIVE = "codex_smoke_preview"
# A documentation address (TEST-NET-1): no real host can mount with it.
DRIVE_SMOKE_NFS_CLIENT = "192.0.2.123"
# The API resource phase reads the Drive system log up to the start of today (UTC):
# entries before it no longer change, so the route and its action answer alike.
DRIVE_SMOKE_LOG_BEFORE = datetime.now(UTC).strftime("%Y-%m-%dT00:00:00Z")
# Shown in a recorded call's arguments in place of a value read from the console.
CONSOLE_VALUE = "<read from the console>"
# Added to a floor plan's title by the InnerSpace rename lifecycle, then taken off again.
INNERSPACE_RENAME_SUFFIX = " smoke"
# A floor attenuation the InnerSpace lifecycle sets, and the one it uses when the floor already has it.
INNERSPACE_FLOOR_DB = (25.0, 30.0)


SERVER_PACKAGES = {
    "network": "unifi-network-mcp",
    "protect": "unifi-protect-mcp",
    "access": "unifi-access-mcp",
    "sitemanager": "unifi-sitemanager-mcp",
    "innerspace": "unifi-innerspace-mcp",
    "drive": "unifi-drive-mcp",
}

# Servers that ship a support-bundle service. Site Manager, InnerSpace and Drive have none.
SUPPORT_BUNDLE_SERVERS = ("network", "protect", "access")


SERVER_CONFIGS = {
    "network": {
        "main": "unifi_network_mcp.main",
        "runtime": "unifi_network_mcp.runtime",
        "bootstrap": "unifi_network_mcp.bootstrap",
        "categories": "unifi_network_mcp.categories",
        "jobs": "unifi_network_mcp.jobs",
        "tool_index": "unifi_network_mcp.tool_index",
        "base_package": "unifi_network_mcp.tools",
        "manifest": REPO_ROOT / "apps/network/src/unifi_network_mcp/tools_manifest.json",
        "close": "cleanup",
    },
    "protect": {
        "main": "unifi_protect_mcp.main",
        "runtime": "unifi_protect_mcp.runtime",
        "bootstrap": "unifi_protect_mcp.bootstrap",
        "categories": "unifi_protect_mcp.categories",
        "jobs": "unifi_protect_mcp.jobs",
        "tool_index": "unifi_protect_mcp.tool_index",
        "base_package": "unifi_protect_mcp.tools",
        "manifest": REPO_ROOT / "apps/protect/src/unifi_protect_mcp/tools_manifest.json",
        "prefix": "protect",
        "server_label": "UniFi Protect",
        "close": "close",
    },
    "access": {
        "main": "unifi_access_mcp.main",
        "runtime": "unifi_access_mcp.runtime",
        "bootstrap": "unifi_access_mcp.bootstrap",
        "categories": "unifi_access_mcp.categories",
        "jobs": "unifi_access_mcp.jobs",
        "tool_index": "unifi_access_mcp.tool_index",
        "base_package": "unifi_access_mcp.tools",
        "manifest": REPO_ROOT / "apps/access/src/unifi_access_mcp/tools_manifest.json",
        "prefix": "access",
        "server_label": "UniFi Access",
        "close": "close",
    },
    "sitemanager": {
        "main": "unifi_sitemanager_mcp.main",
        "runtime": "unifi_sitemanager_mcp.runtime",
        "bootstrap": "unifi_sitemanager_mcp.bootstrap",
        "categories": "unifi_sitemanager_mcp.categories",
        "jobs": "unifi_sitemanager_mcp.jobs",
        "tool_index": "unifi_sitemanager_mcp.tool_index",
        "base_package": "unifi_sitemanager_mcp.tools",
        "manifest": REPO_ROOT / "apps/sitemanager/src/unifi_sitemanager_mcp/tools_manifest.json",
        "prefix": "sitemanager",
        "server_label": "UniFi Site Manager",
        "close": "close",
    },
    "innerspace": {
        "main": "unifi_innerspace_mcp.main",
        "runtime": "unifi_innerspace_mcp.runtime",
        "bootstrap": "unifi_innerspace_mcp.bootstrap",
        "categories": "unifi_innerspace_mcp.categories",
        "jobs": "unifi_innerspace_mcp.jobs",
        "tool_index": "unifi_innerspace_mcp.tool_index",
        "base_package": "unifi_innerspace_mcp.tools",
        "manifest": REPO_ROOT / "apps/innerspace/src/unifi_innerspace_mcp/tools_manifest.json",
        "prefix": "innerspace",
        "server_label": "UniFi InnerSpace",
        "close": "close",
    },
    "drive": {
        "main": "unifi_drive_mcp.main",
        "runtime": "unifi_drive_mcp.runtime",
        "bootstrap": "unifi_drive_mcp.bootstrap",
        "categories": "unifi_drive_mcp.categories",
        "jobs": "unifi_drive_mcp.jobs",
        "tool_index": "unifi_drive_mcp.tool_index",
        "base_package": "unifi_drive_mcp.tools",
        "manifest": REPO_ROOT / "apps/drive/src/unifi_drive_mcp/tools_manifest.json",
        "prefix": "drive",
        "server_label": "UniFi Drive",
        "close": "close",
        # No startup login: the first read logs in, so it is the connection check.
        "connect_probe": "drive_get_system_info",
    },
}


# Site Manager reads one cloud account, so every list is one small page and
# every detail argument comes from that family's own list results.
SITEMANAGER_KEY_VAR = "UNIFI_SITEMANAGER_API_KEY"
SITEMANAGER_PAGE_SIZE = 5
SITEMANAGER_BASE_READS: dict[str, dict[str, Any]] = {
    "sitemanager_list_hosts": {"page_size": SITEMANAGER_PAGE_SIZE},
    "sitemanager_list_sites": {"page_size": SITEMANAGER_PAGE_SIZE},
    "sitemanager_list_sdwan_configs": {},
    "sitemanager_list_devices": {"page_size": SITEMANAGER_PAGE_SIZE},
    "sitemanager_get_isp_metrics": {"metric_type": "5m", "duration": "24h", "period_limit": 1},
}
# Detail tool -> the read its arguments come from.
SITEMANAGER_DETAIL_SOURCES = {
    "sitemanager_get_host": "sitemanager_list_hosts",
    "sitemanager_get_sdwan_config": "sitemanager_list_sdwan_configs",
    "sitemanager_get_sdwan_config_status": "sitemanager_list_sdwan_configs",
    "sitemanager_query_isp_metrics": "sitemanager_list_sites",
}
SITEMANAGER_DOMAIN_READS = (*SITEMANAGER_BASE_READS, *SITEMANAGER_DETAIL_SOURCES)
SITEMANAGER_NO_KEY_REASON = (
    "No Site Manager API key configured (UNIFI_SITEMANAGER_API_KEY, _FILE or _COMMAND); "
    "target skipped and not validated"
)


class SiteManagerSetupError(ConnectionError):
    """Site Manager setup failed; the reason is already recorded in the report."""


STREAM_OR_HEAVY_READS = {
    "access_subscribe_events",
    "protect_subscribe_events",
    "protect_export_clip",
}

KNOWN_CONTROLLER_ISSUE_READS = {
    "access_get_activity_summary": "Access activities histogram returns controller CODE_SYSTEM_ERROR -3",
}

KNOWN_CONTROLLER_ISSUE_MARKERS = {
    "access_get_activity_summary": ("CODE_SYSTEM_ERROR", r"API code -3\b"),
    # Network 11 no longer serves anomalies; the tool says so instead of an empty success.
    "unifi_get_anomalies": (r"Anomalies are unavailable on this controller",),
    "unifi_create_firewall_policy": (
        "FirewallPolicyCreateRespondTrafficPolicyNotAllowed",
        "Firewall policy create respond traffic not allowed",
    ),
}


RISKY_OPERATION_NAMES = {
    "unifi_update_threat_management_settings",
    "access_lock_door",
    "access_reboot_device",
    "access_revoke_credential",
    "access_unlock_door",
    "protect_delete_recording",
    "protect_reboot_camera",
    "protect_ptz_move",
    "protect_ptz_preset",
    "protect_ptz_zoom",
    "protect_toggle_recording",
    "protect_trigger_chime",
    "unifi_adopt_device",
    "unifi_authorize_guest",
    "unifi_block_client",
    "unifi_force_provision_device",
    "unifi_force_reconnect_client",
    "unifi_forget_client",
    "unifi_locate_device",
    "unifi_power_cycle_port",
    "unifi_reboot_device",
    "unifi_revoke_voucher",
    "unifi_set_device_led",
    "unifi_set_site_leds",
    "unifi_toggle_device",
    "unifi_trigger_rf_scan",
    "unifi_trigger_speedtest",
    "unifi_unauthorize_guest",
    "unifi_unblock_client",
    "unifi_upgrade_device",
}


# Destructive if confirmed, but their preview only reads and validates, so the preview phase
# still covers them. Nothing here is ever confirmed outside a named lifecycle.
PREVIEWED_DESTRUCTIVE_NAMES = {
    "access_create_credential",
    "access_create_visitor",
    "access_update_device_config",
    "access_update_policy",
    "drive_add_nfs_connection",
    "drive_set_file_service",
    "drive_update_nfs_connection",
    "protect_alarm_create_rule",
    "protect_alarm_disarm",
    "protect_alarm_fire_webhook",
    "protect_alarm_update_rule",
    "protect_merge_known_faces",
    "protect_toggle_rtsp",
    "protect_update_ai_policy",
    "protect_update_camera_settings",
    "protect_update_known_face",
    "protect_update_known_license_plate",
    "protect_update_sensor_settings",
    "unifi_create_acl_rule",
    "unifi_create_ap_group",
    "unifi_create_content_filter",
    "unifi_create_dns_record",
    "unifi_create_dynamic_dns",
    "unifi_create_firewall_policy",
    "unifi_create_ips_suppression",
    "unifi_create_nat_rule",
    "unifi_create_network",
    "unifi_create_oon_policy",
    "unifi_create_port_forward",
    "unifi_create_qos_rule",
    "unifi_create_route",
    "unifi_create_simple_port_forward",
    "unifi_create_simple_qos_rule",
    "unifi_create_traffic_route",
    "unifi_create_voucher",
    "unifi_create_wlan",
    "unifi_reorder_firewall_policies",
    "unifi_set_acl_rule_order",
    "unifi_set_client_fixed_ap",
    "unifi_set_client_ip_settings",
    "unifi_set_device_outdoor_mode",
    "unifi_set_firewall_policy_order",
    "unifi_set_jumbo_frames",
    "unifi_toggle_firewall_policy",
    "unifi_toggle_nat_rule",
    "unifi_toggle_oon_policy",
    "unifi_toggle_port_forward",
    "unifi_toggle_qos_rule_enabled",
    "unifi_toggle_traffic_route",
    "unifi_toggle_wlan",
    "unifi_update_acl_rule",
    "unifi_update_ap_group",
    "unifi_update_autobackup_settings",
    "unifi_update_client_group",
    "unifi_update_content_filter",
    "unifi_update_dns_record",
    "unifi_update_dynamic_dns",
    "unifi_update_firewall_group",
    "unifi_update_firewall_policy",
    "unifi_update_gateway_settings",
    "unifi_update_mdns_settings",
    "unifi_update_nat_rule",
    "unifi_update_oon_policy",
    "unifi_update_port_forward",
    "unifi_update_qos_rule",
    "unifi_update_route",
    "unifi_update_snmp_settings",
    "unifi_update_switch_stp",
    "unifi_update_teleport_settings",
    "unifi_update_traffic_route",
    "unifi_update_usergroup",
    "unifi_update_vpn_client_state",
    "unifi_update_vpn_server_alternate_address",
    "unifi_update_vpn_server_state",
    "unifi_update_wlan",
}


# Updates whose preview needs a proposal as well as an object to preview it on: the parameter that
# names the object, and the proposal. Never confirmed.
PREVIEWED_UPDATES: dict[str, tuple[str, dict[str, Any]]] = {
    "protect_toggle_rtsp": ("camera_id", {"enabled": True}),
    "unifi_update_content_filter": ("filter_id", {"filter_data": {"name": f"{RUN_PREFIX}-preview"}}),
    "unifi_update_firewall_group": ("group_id", {"update_data": {"name": f"{RUN_PREFIX}-preview"}}),
}


# A read for each server's general read tool to run, one that needs no arguments.
DISPATCHED_READS = {
    "unifi_read": "unifi_get_system_info",
    "protect_read": "protect_get_system_info",
    "access_read": "access_get_system_info",
    "innerspace_read": "innerspace_get_status",
    "drive_read": "drive_get_system_info",
}


def _compact_json_bytes(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _content_bytes(content: Any) -> int:
    if not isinstance(content, list):
        return 0

    total = 0
    for block in content:
        text = getattr(block, "text", None)
        if isinstance(text, str):
            total += len(text.encode("utf-8"))
            continue
        data = getattr(block, "data", None)
        if isinstance(data, str):
            total += len(data.encode("utf-8"))
            continue
        if hasattr(block, "model_dump"):
            block = block.model_dump(mode="json", exclude_none=True)
        total += _compact_json_bytes(block)
    return total


def measure_tool_result_sizes(raw: Any) -> dict[str, int]:
    """Measure content and structured result sizes without altering the result."""
    if isinstance(raw, CallToolResult):
        content = raw.content
        structured = raw.structured_content
    elif isinstance(raw, tuple) and len(raw) == 2:
        content, structured = raw
    else:
        content = raw if isinstance(raw, list) else []
        structured = None

    content_bytes = _content_bytes(content)
    structured_bytes = _compact_json_bytes(structured) if structured is not None else 0
    return {
        "content_bytes": content_bytes,
        "structured_bytes": structured_bytes,
        "combined_response_bytes": content_bytes + structured_bytes,
    }


# InnerSpace plan image resources: one template per image type, and the file header each must start with.
INNERSPACE_IMAGE_TEMPLATES = {
    "image/png": "innerspace://plans/{plan_id}/image",
    "image/jpeg": "innerspace://plans/{plan_id}/image.jpg",
}
INNERSPACE_IMAGE_MAGIC = {"image/png": b"\x89PNG\r\n\x1a\n", "image/jpeg": b"\xff\xd8\xff"}


@dataclass
class SmokeRecord:
    tool: str
    phase: str
    status: str
    args: dict[str, Any] = field(default_factory=dict)
    duration_ms: int = 0
    success: bool | None = None
    error: str | None = None
    summary: dict[str, Any] = field(default_factory=dict)
    content_bytes: int | None = None
    structured_bytes: int | None = None
    combined_response_bytes: int | None = None


@dataclass
class SmokeReport:
    server: str
    started_at: str
    finished_at: str | None = None
    connected: bool = False
    records: list[SmokeRecord] = field(default_factory=list)
    created_resources: list[dict[str, Any]] = field(default_factory=list)
    cleaned_resources: list[dict[str, Any]] = field(default_factory=list)
    pending_approval: list[dict[str, Any]] = field(default_factory=list)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run live smoke checks against UniFi MCP tools.")
    parser.add_argument(
        "--server",
        choices=["network", "protect", "access", "sitemanager", "innerspace", "drive", "all"],
        required=False,
        help="Required for MCP-direct phases. Ignored for --phase api-actions / api-resources / api-streams.",
    )
    parser.add_argument(
        "--phase",
        choices=[
            "inventory",
            "readonly",
            "preview",
            "lifecycle",
            "approved",
            "safe",
            "support",
            "api-actions",
            "api-resources",
            "api-streams",
        ],
        default="safe",
        help=(
            "'safe' runs readonly, preview, and lifecycles on objects the run creates. "
            "'support' explicitly authorizes read-only support connectivity probes over stdio "
            "in all registration modes. "
            "'approved' runs explicitly approved mutations. "
            "'api-actions' is a manual-only phase: spins up unifi-api-server locally, "
            "registers the .env-configured controllers, exercises read-only tools "
            "via POST /v1/actions/{tool}, and compares to the latest MCP-direct "
            "baseline. "
            "'api-resources' is also manual-only: same bootstrap, but exercises "
            "GET /v1/sites/{site}/{resource} endpoints and (where the tool "
            "equivalent exists) compares the data payload to the action endpoint. "
            "'api-streams' is also manual-only: same bootstrap, but opens an SSE "
            "client to GET /v1/streams/{product}/events for each registered "
            "controller and verifies frames flow within a 35s window."
        ),
    )
    parser.add_argument("--report-dir", default="live-smoke-results")
    parser.add_argument("--delay", type=float, default=0.25, help="Delay between tool calls in seconds.")
    parser.add_argument("--tool", action="append", default=[], help="Restrict to one or more tool names.")
    parser.add_argument("--include-heavy-reads", action="store_true")
    parser.add_argument("--interactive-risky", action="store_true")
    parser.add_argument(
        "--support-plugin-root",
        type=Path,
        help="For support only: marketplace checkout root; launch its pinned plugin commands.",
    )
    args = parser.parse_args()
    if args.support_plugin_root and args.phase != "support":
        parser.error("--support-plugin-root requires --phase support")
    if args.phase == "support" and (args.tool or args.include_heavy_reads or args.interactive_risky):
        parser.error("support runs its complete fixed read-only matrix; tool/risky/heavy filters are not supported")
    if args.phase not in {"api-actions", "api-resources", "api-streams"} and not args.server:
        parser.error(
            "--server is required unless --phase api-actions, --phase api-resources, or --phase api-streams is used"
        )
    return args


def load_manifest(server_key: str) -> dict[str, Any]:
    with SERVER_CONFIGS[server_key]["manifest"].open() as fh:
        return json.load(fh)


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True, default=str) + "\n")


def run_all_servers(args: argparse.Namespace) -> int:
    failures = 0
    for server_key, package in SERVER_PACKAGES.items():
        cmd = [
            "uv",
            "run",
            "--package",
            package,
            "python",
            str(Path(__file__).resolve()),
            "--server",
            server_key,
            "--phase",
            args.phase,
            "--report-dir",
            args.report_dir,
            "--delay",
            str(args.delay),
        ]
        if args.include_heavy_reads:
            cmd.append("--include-heavy-reads")
        if args.interactive_risky:
            cmd.append("--interactive-risky")
        for tool in args.tool:
            cmd.extend(["--tool", tool])
        print(f"\n=== {server_key}: {' '.join(cmd)} ===", flush=True)
        completed = subprocess.run(cmd, cwd=REPO_ROOT, check=False)
        if completed.returncode != 0:
            failures += 1
    return 1 if failures else 0


def configure_environment() -> None:
    load_dotenv(REPO_ROOT / ".env", override=True)
    os.environ["UNIFI_TOOL_REGISTRATION_MODE"] = "eager"
    os.environ["UNIFI_TOOL_PERMISSION_MODE"] = "confirm"
    os.environ["UNIFI_AUTO_CONFIRM"] = "false"
    os.environ["UNIFI_MCP_LOG_LEVEL"] = "WARNING"
    os.environ["UNIFI_MCP_DIAGNOSTICS"] = "false"


def sitemanager_credential_state() -> tuple[str, str]:
    """Whether a Site Manager key is configured, without resolving it.

    Returns ``("absent", reason)``, ``("present", "")`` or ``("failed", reason)``.
    Call after :func:`configure_environment`. The settings file named by
    ``UNIFI_SETTINGS_FILE`` is applied first, as the server does, so a key kept
    only there counts. The spellings checked are exactly those the server's own
    resolver reads; no value is read and no ``_FILE``/``_COMMAND`` provider is
    run. Resolving and validating a present key is left to the server.
    """
    from unifi_mcp_shared import bootstrap as shared_bootstrap

    shared_bootstrap.load_process_env()
    spellings = [SITEMANAGER_KEY_VAR] + [
        f"{SITEMANAGER_KEY_VAR}{suffix}" for suffix, _reader in shared_bootstrap._SECRET_READERS
    ]
    if any(os.getenv(name) for name in spellings):
        return "present", ""
    settings = shared_bootstrap._SETTINGS_REPORT
    if settings is not None and settings.state in {"missing", "ignored"}:
        return (
            "failed",
            "UNIFI_SETTINGS_FILE is set but could not be applied, so whether a Site Manager key is "
            "configured is unknown; fix the settings file",
        )
    return "absent", SITEMANAGER_NO_KEY_REASON


def required_params(tool: dict[str, Any]) -> list[str]:
    return list(tool.get("schema", {}).get("input", {}).get("required") or [])


def is_read_only(tool: dict[str, Any]) -> bool:
    return tool.get("annotations", {}).get("readOnlyHint") is True


def is_destructive(tool: dict[str, Any]) -> bool:
    return tool.get("annotations", {}).get("destructiveHint") is True


def collection_items(payload: Any) -> dict[str, list[dict[str, Any]]]:
    found: dict[str, list[dict[str, Any]]] = {}

    def walk(value: Any, key: str = "") -> None:
        if isinstance(value, dict):
            for child_key, child_value in value.items():
                walk(child_value, child_key)
        elif isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            found.setdefault(key, []).extend(value)

    walk(payload)
    return found


def first_value(item: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        value = item.get(key)
        if value not in (None, ""):
            return value
    return None


def looks_ptz_capable(item: dict[str, Any]) -> bool:
    markers = (
        "is_ptz",
        "isPtz",
        "is_ptz_camera",
        "ptz",
        "ptz_capable",
        "has_ptz",
        "pan_tilt_zoom",
    )
    for key in markers:
        value = item.get(key)
        if value is True or (isinstance(value, dict) and value):
            return True
    model_text = " ".join(str(item.get(key, "")) for key in ("name", "model", "type", "display_name")).lower()
    return "ptz" in model_text


def find_int_by_key(value: Any, keys: tuple[str, ...]) -> int | None:
    if isinstance(value, dict):
        for key, child in value.items():
            if key in keys:
                try:
                    return int(child)
                except (TypeError, ValueError):
                    pass
            found = find_int_by_key(child, keys)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = find_int_by_key(child, keys)
            if found is not None:
                return found
    return None


# Read tools whose required argument only another read tool returns:
# {tool: {param: (source tool, key in its successful result)}}.
READ_ARGUMENT_SOURCES: dict[str, dict[str, tuple[str, str]]] = {
    "unifi_compare_firewall_snapshots": {"before_snapshot_id": ("unifi_save_firewall_snapshot", "snapshot_id")},
}


class ResourceCache:
    def __init__(self) -> None:
        self.by_collection: dict[str, list[dict[str, Any]]] = {}
        self.by_tool: dict[str, Any] = {}

    def remember(self, tool: str, result: Any) -> None:
        self.by_tool[tool] = result
        for key, items in collection_items(result).items():
            self.by_collection.setdefault(key, []).extend(items)

    def items(self, *collections: str) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        for collection in collections:
            output.extend(self.by_collection.get(collection, []))
        return output

    def items_from_tool(self, tool: str, collection: str) -> list[dict[str, Any]]:
        return collection_items(self.by_tool.get(tool, {})).get(collection, [])

    def id_from(self, collections: tuple[str, ...], keys: tuple[str, ...] = ("id", "_id", "mac", "mac_address")) -> Any:
        for item in self.items(*collections):
            value = first_value(item, keys)
            if value is not None:
                return value
        return None

    def id_from_tool(
        self,
        tool: str,
        collection: str,
        keys: tuple[str, ...] = ("id", "_id", "mac", "mac_address"),
    ) -> Any:
        for item in self.items_from_tool(tool, collection):
            value = first_value(item, keys)
            if value is not None:
                return value
        return None

    def device_mac(self, prefer: str | None = None, *, fallback: bool = True) -> Any:
        devices = self.items("devices")
        if prefer:
            preferred = [
                item
                for item in devices
                if prefer.lower() in str(item.get("type", "")).lower()
                or prefer.lower() in str(item.get("model", "")).lower()
                or prefer.lower() in str(item.get("device_category", "")).lower()
                or prefer.lower() in str(item.get("displayable_version", "")).lower()
            ]
            for item in preferred:
                value = first_value(item, ("mac", "mac_address", "id", "_id"))
                if value:
                    return value
            if not fallback:
                return None
        for item in devices:
            value = first_value(item, ("mac", "mac_address", "id", "_id"))
            if value:
                return value
        return None

    def client_mac(self) -> Any:
        return self.id_from(("clients",), ("mac", "mac_address", "id", "_id"))

    def client_ip(self) -> Any:
        for item in self.items("clients"):
            value = first_value(item, ("ip", "ip_address", "fixed_ip"))
            if value:
                return value
        return None


class LiveSmokeRunner:
    def __init__(self, server_key: str, args: argparse.Namespace) -> None:
        self.server_key = server_key
        self.args = args
        self.config = SERVER_CONFIGS[server_key]
        self.manifest = load_manifest(server_key)
        self.cache = ResourceCache()
        self.report = SmokeReport(server=server_key, started_at=datetime.now(UTC).isoformat())
        self.server: Any | None = None
        self.connection_manager: Any | None = None

    async def setup(self) -> None:
        configure_environment()
        if self.server_key == "sitemanager":
            # Importing the server resolves its key with the server's own
            # resolver, which exits on a key it cannot resolve.
            try:
                main_mod = importlib.import_module(self.config["main"])
                runtime_mod = importlib.import_module(self.config["runtime"])
            except SystemExit as exc:
                self.setup_failed(
                    "Site Manager API key is configured but could not be resolved "
                    f"(exit code {exc.code}); the server's [credentials] log names the cause"
                )
                raise SiteManagerSetupError(self.report.records[-1].error) from None
        else:
            main_mod = importlib.import_module(self.config["main"])
            runtime_mod = importlib.import_module(self.config["runtime"])
        bootstrap_mod = importlib.import_module(self.config["bootstrap"])
        categories_mod = importlib.import_module(self.config["categories"])
        jobs_mod = importlib.import_module(self.config["jobs"])
        tool_index_mod = importlib.import_module(self.config["tool_index"])
        registration_mod = importlib.import_module("unifi_mcp_shared.tool_registration")

        self.server = runtime_mod.server
        self.connection_manager = runtime_mod.connection_manager
        probe = self.config.get("connect_probe")
        if not probe:
            self.report.connected = await self.connection_manager.initialize()
            if not self.report.connected:
                self.abort_unconnected()

        kwargs = {
            "mode": bootstrap_mod.UNIFI_TOOL_REGISTRATION_MODE,
            "server": self.server,
            "original_tool_decorator": main_mod._original_tool_decorator,
            "tool_index_handler": tool_index_mod.tool_index_handler,
            "start_async_tool": jobs_mod.start_async_tool,
            "get_job_status": jobs_mod.get_job_status,
            "register_tool": tool_index_mod.register_tool,
            "tool_module_map": categories_mod.TOOL_MODULE_MAP,
            "setup_lazy_loading": categories_mod.setup_lazy_loading,
            "base_package": self.config["base_package"],
            "config": runtime_mod.config,
            "logger": bootstrap_mod.logger,
        }
        support_service = getattr(runtime_mod, "support_bundle_service", None)
        if support_service is not None:
            kwargs["support_bundle_handler"] = support_service.generate
        if self.config.get("prefix"):
            kwargs["prefix"] = self.config["prefix"]
            kwargs["server_label"] = self.config["server_label"]
        await registration_mod.register_tools_for_mode(**kwargs)
        if self.server_key == "innerspace" and await main_mod.plan_image_resource_enabled():
            # Registered by the server's startup, not by the shared tool registration.
            importlib.import_module("unifi_innerspace_mcp.resources.plan_image").register_plan_image_resource()
        if probe:
            await self.call(probe, {}, "seed")
            self.report.connected = bool(self.connection_manager.is_connected)
            if not self.report.connected:
                self.abort_unconnected()

    def abort_unconnected(self) -> None:
        detail = getattr(self.connection_manager, "last_connection_error", None)
        suffix = f": {detail}" if detail else ""
        error = "Live smoke could not connect or authenticate; aborting before tool execution" + suffix
        self.setup_failed(error)
        raise ConnectionError(error)

    def setup_failed(self, error: str) -> None:
        self.report.records.append(
            SmokeRecord(tool="__setup__", phase="setup", status="failed", success=False, error=error)
        )

    def scrub(self, text: str) -> str:
        """Remove the Site Manager key from text bound for the report."""
        if self.server_key != "sitemanager" or not self.connection_manager:
            return text
        key = getattr(self.connection_manager, "_api_key", "")
        return text.replace(key, "***REDACTED***") if key else text

    async def close(self) -> None:
        if not self.connection_manager:
            return
        close_name = self.config["close"]
        close_fn = getattr(self.connection_manager, close_name, None)
        if close_fn:
            await close_fn()

    async def call(
        self, tool: str, args: dict[str, Any], phase: str, *, report_args: dict[str, Any] | None = None
    ) -> SmokeRecord:
        """Call one tool and record it; ``report_args`` stand in for ``args`` that carry console values."""
        assert self.server is not None
        started = time.perf_counter()
        record = SmokeRecord(tool=tool, phase=phase, status="error", args=args if report_args is None else report_args)
        try:
            raw = await self.server.call_tool(tool, args)
            sizes = measure_tool_result_sizes(raw)
            record.content_bytes = sizes["content_bytes"]
            record.structured_bytes = sizes["structured_bytes"]
            record.combined_response_bytes = sizes["combined_response_bytes"]
            data = self.unwrap_result(raw)
            record.duration_ms = int((time.perf_counter() - started) * 1000)
            record.success = data.get("success") if isinstance(data, dict) else None
            record.status = "ok" if record.success is not False else "failed"
            if isinstance(data, dict):
                if data.get("error"):
                    record.error = self.scrub(str(data["error"]))
                record.summary = summarize_payload(data)
                if "error" in record.summary:
                    record.summary["error"] = self.scrub(str(record.summary["error"]))
                self.cache.remember(tool, data)
                if self.expected_fixture_miss(tool, record.error) or self.expected_known_controller_issue(
                    tool, record.error
                ):
                    record.status = "skipped"
                    record.success = None
        except Exception as exc:
            record.duration_ms = int((time.perf_counter() - started) * 1000)
            record.status = "exception"
            record.success = False
            # Site Manager transport exceptions can carry request headers, InnerSpace and Drive ones console values.
            by_class = self.server_key in ("sitemanager", "innerspace", "drive")
            record.error = f"unexpected {type(exc).__name__}" if by_class else str(exc)
        self.report.records.append(record)
        print(f"{self.server_key} {phase} {record.status}: {tool} ({record.duration_ms}ms)", flush=True)
        if self.args.delay:
            await asyncio.sleep(self.args.delay)
        return record

    def expected_fixture_miss(self, tool: str, error: str | None) -> bool:
        if tool == "unifi_get_pdu_outlets" and error and "not a Smart Power PDU" in error:
            return True
        if tool == "protect_alarm_arm" and error and "No arm profiles found" in error:
            return True
        return False

    def expected_known_controller_issue(self, tool: str, error: str | None) -> bool:
        markers = KNOWN_CONTROLLER_ISSUE_MARKERS.get(tool)
        if not markers or not error:
            return False
        return all(re.search(marker, error) for marker in markers)

    def unwrap_result(self, raw: Any) -> dict[str, Any]:
        if isinstance(raw, CallToolResult):
            if isinstance(raw.structured_content, dict):
                meta_result = raw.structured_content.get("result")
                return meta_result if isinstance(meta_result, dict) else raw.structured_content
            content = raw.content
        else:
            content = raw[0] if isinstance(raw, tuple) and raw else raw
        if isinstance(raw, tuple) and len(raw) > 1 and isinstance(raw[1], dict):
            meta_result = raw[1].get("result")
            if isinstance(meta_result, dict):
                return meta_result
        if isinstance(content, list) and content:
            text = getattr(content[0], "text", None)
            if text:
                return json.loads(text)
        if isinstance(raw, dict):
            return raw
        return {"success": False, "error": f"Unrecognized tool result shape: {type(raw).__name__}"}

    async def run(self) -> None:
        if self.args.phase == "inventory":
            self.inventory()
            return

        if self.server_key == "sitemanager":
            # Every Site Manager tool is read-only: preview, lifecycle and
            # approved phases have nothing to run.
            if self.args.phase in ("readonly", "safe"):
                await self.run_sitemanager_reads()
            return

        if self.server_key == "innerspace" and not await self.innerspace_app_ready():
            return

        await self.seed_read_lists()

        if self.args.phase in ("readonly", "safe"):
            await self.run_readonly()
            if self.server_key == "innerspace" and any(
                tool["name"] == "innerspace_get_plan_asset" for tool in self.selected_tools()
            ):
                await self.run_innerspace_resources()
        if self.args.phase in ("preview", "safe"):
            await self.run_previews()
        if self.args.phase in ("lifecycle", "safe"):
            await self.run_lifecycles()
        if self.args.phase == "approved":
            await self.run_approved()

    async def innerspace_app_ready(self) -> bool:
        """Read the InnerSpace app status first. Not installed or not running: every other read is skipped.

        A status read that fails, or whose ``installed`` and ``running`` are not both booleans (empty or
        redacted), is not a verdict on the app, so the reads then run and report their own errors.
        """
        record = await self.call("innerspace_get_status", {}, "seed")
        status = (self.cache.by_tool.get("innerspace_get_status") or {}).get("data")
        status = status if isinstance(status, dict) else {}
        known = isinstance(status.get("installed"), bool) and isinstance(status.get("running"), bool)
        if record.status != "ok" or not known or (status["installed"] and status["running"]):
            return True
        state = "not running" if status.get("installed") else "not installed"
        for tool in self.selected_tools():
            # Domain tools carry a permission category; the meta-tools do not read the console.
            if tool["name"] != "innerspace_get_status" and tool.get("permission_category"):
                self.skip(tool["name"], "readonly", f"InnerSpace is {state} on this console")
        return False

    async def run_innerspace_resources(self) -> None:
        """Read every plan's image through the resource its asset names, and check the other type's refuses it.

        Records the template, never the URI with its plan id, and only the MIME type, the byte count and
        whether the file header matches.
        """
        plans = ((self.cache.by_tool.get("innerspace_list_floor_plans") or {}).get("data") or {}).get("floor_plans")
        if not plans:
            self.skip("innerspace plan image resource", "resources", "no floor plans listed")
            return
        for plan in plans:
            plan_id = plan.get("id")
            try:
                asset = self.unwrap_result(
                    await self.server.call_tool("innerspace_get_plan_asset", {"plan_id": plan_id})
                )
            except Exception as exc:
                self.report.records.append(
                    SmokeRecord(
                        tool="innerspace plan image resource",
                        phase="resources",
                        status="exception",
                        success=False,
                        error=f"plan asset read raised {type(exc).__name__}",
                    )
                )
                continue
            data = asset.get("data") if isinstance(asset, dict) else None
            content_type = data.get("content_type") if isinstance(data, dict) else None
            if content_type not in INNERSPACE_IMAGE_TEMPLATES or not data.get("resource_uri"):
                self.skip("innerspace plan image resource", "resources", "no plan image resource for this plan")
                continue
            await self.read_innerspace_image(
                INNERSPACE_IMAGE_TEMPLATES[content_type], data["resource_uri"], content_type
            )
            for other_type, template in INNERSPACE_IMAGE_TEMPLATES.items():
                if other_type != content_type:
                    await self.read_innerspace_image(template, template.format(plan_id=plan_id), None)

    async def read_innerspace_image(self, template: str, uri: str, expected_type: str | None) -> None:
        """Read one image resource. ``expected_type`` ``None`` is the negative control: the read must be refused."""
        started = time.perf_counter()
        record = SmokeRecord(tool=template, phase="resources", status="error")
        try:
            (content, *_rest) = await self.server.read_resource(uri)
            body = content.content if isinstance(content.content, bytes) else b""
            if expected_type is None:
                record.status, record.success = "failed", False
                record.error = "the other image type's resource served the image"
            else:
                magic = INNERSPACE_IMAGE_MAGIC[expected_type]
                record.summary = {
                    "mime_type": content.mime_type,
                    "bytes": len(body),
                    "magic_ok": body.startswith(magic),
                }
                ok = content.mime_type == expected_type and body.startswith(magic)
                record.status, record.success = ("ok", True) if ok else ("failed", False)
        except Exception as exc:
            # Only the type refusal counts: a busy gate, an unreachable console or a missing
            # plan share the "Failed to read" prefix and must not pass the negative control.
            refused = expected_type is None and "the image is a" in str(exc)
            record.status, record.success = ("refused", True) if refused else ("exception", False)
            if not refused:
                record.error = f"unexpected {type(exc).__name__}"
        record.duration_ms = int((time.perf_counter() - started) * 1000)
        self.report.records.append(record)
        print(f"{self.server_key} resources {record.status}: {template} ({record.duration_ms}ms)", flush=True)

    def selected_tools(self) -> list[dict[str, Any]]:
        tools = list(self.manifest["tools"])
        if self.args.tool:
            selected = set(self.args.tool)
            tools = [tool for tool in tools if tool["name"] in selected]
        return tools

    def inventory(self) -> None:
        tools = self.selected_tools()
        for tool in tools:
            self.report.records.append(
                SmokeRecord(
                    tool=tool["name"],
                    phase="inventory",
                    status=self.safety_tier(tool),
                    summary={
                        "read_only": is_read_only(tool),
                        "destructive": is_destructive(tool),
                        "required": required_params(tool),
                        "permission_action": tool.get("permission_action"),
                        "permission_category": tool.get("permission_category"),
                    },
                )
            )

    def safety_tier(self, tool: dict[str, Any]) -> str:
        name = tool["name"]
        if name in STREAM_OR_HEAVY_READS:
            return "defer_heavy_read"
        if is_read_only(tool):
            return "read_only"
        if name in RISKY_OPERATION_NAMES or (is_destructive(tool) and name not in PREVIEWED_DESTRUCTIVE_NAMES):
            return "requires_approval"
        if "confirm" in tool.get("schema", {}).get("input", {}).get("properties", {}):
            return "preview_or_safe_lifecycle"
        return "mutating_requires_review"

    async def seed_read_lists(self) -> None:
        seed_names = self.preview_seed_tool_names()
        manifest_by_name = {tool["name"]: tool for tool in self.manifest["tools"]}
        candidate_tools = list(self.selected_tools())
        candidate_tools.extend(manifest_by_name[name] for name in sorted(seed_names) if name in manifest_by_name)
        seed_tools = []
        seen: set[str] = set()
        for tool in candidate_tools:
            name = tool["name"]
            if name in seen or name in self.cache.by_tool:
                continue
            seen.add(name)
            if not is_read_only(tool) or required_params(tool) or name in STREAM_OR_HEAVY_READS:
                continue
            if name in seed_names or "list_" in name or name.endswith("_status") or name.endswith("_info"):
                seed_tools.append(tool)
        for tool in seed_tools:
            await self.call(tool["name"], {}, "seed")

    def preview_seed_tool_names(self) -> set[str]:
        selected_names = {tool["name"] for tool in self.selected_tools()}
        dependencies = {
            "protect_update_chime": {"protect_list_chimes"},
            "protect_update_sensor_settings": {"protect_list_sensors"},
            "protect_update_viewer": {"protect_list_viewers", "protect_list_liveviews"},
            "unifi_update_traffic_route": {"unifi_list_traffic_routes"},
            "protect_toggle_rtsp": {"protect_list_cameras"},
            "unifi_update_content_filter": {"unifi_list_content_filters"},
            "unifi_update_firewall_group": {"unifi_list_firewall_groups"},
            "drive_set_file_service": {"drive_get_file_services"},
            "drive_add_nfs_connection": {"drive_list_shared_drives", "drive_list_nfs_connections"},
            "drive_update_nfs_connection": {"drive_list_nfs_connections"},
            "drive_create_shared_drive": {"drive_list_storage_pools"},
        }
        seed_names: set[str] = set()
        for tool_name, names in dependencies.items():
            if tool_name in selected_names:
                seed_names.update(names)
        return seed_names

    async def run_readonly(self) -> None:
        # A read whose argument only another read returns runs after that read.
        tools = sorted(self.selected_tools(), key=lambda tool: tool["name"] in READ_ARGUMENT_SOURCES)
        for tool in tools:
            name = tool["name"]
            if not is_read_only(tool):
                continue
            if name in STREAM_OR_HEAVY_READS and not self.args.include_heavy_reads:
                self.skip(name, "readonly", "heavy or streaming read deferred")
                continue
            if name in DISPATCHED_READS:
                # The general read tool runs whichever read it is given.
                await self.call(name, {"tool": DISPATCHED_READS[name]}, "readonly")
                continue
            args, reason = self.args_for_tool(name, required_params(tool))
            if args is None:
                self.skip(name, "readonly", reason)
                continue
            await self.call(name, args, "readonly")
        await self.check_answers({tool["name"] for tool in tools})

    async def check_answers(self, selected: set[str]) -> None:
        """Compare what the list tools answer with the console's own records."""

        async def ask(tool: str) -> dict[str, Any]:
            return self.unwrap_result(await self.server.call_tool(tool, {}))

        for check in answer_checks.CHECKS.get(self.server_key, ()):
            if check.tool not in selected:
                continue
            record = SmokeRecord(tool=check.tool, phase="answers", status="ok", success=True)
            started = time.perf_counter()
            try:
                wrong = await answer_checks.compare(self.server_key, self.connection_manager, check, ask)
                if wrong:
                    record.status, record.success, record.error = "failed", False, "; ".join(wrong)
            except Exception as exc:
                record.status, record.success, record.error = "exception", False, str(exc)
            record.duration_ms = int((time.perf_counter() - started) * 1000)
            self.report.records.append(record)
            detail = f": {record.error}" if record.error else ""
            print(f"{self.server_key} answers {record.status}: {check.tool}{detail}", flush=True)

    async def run_sitemanager_reads(self) -> None:
        """Run the nine Site Manager reads, each once, as bounded single pages."""
        manifest_by_name = {tool["name"]: tool for tool in self.manifest["tools"]}
        selected = {tool["name"] for tool in self.selected_tools()}
        wanted = [name for name in SITEMANAGER_DOMAIN_READS if name in selected]
        sources = {SITEMANAGER_DETAIL_SOURCES[name] for name in wanted if name in SITEMANAGER_DETAIL_SOURCES}
        for name in SITEMANAGER_BASE_READS:
            if name not in wanted and name not in sources:
                continue
            if not is_read_only(manifest_by_name.get(name, {})):
                self.skip(name, "readonly", "not marked read-only in the manifest; not run")
                continue
            phase = "readonly" if name in wanted else "seed"
            await self.call(name, dict(SITEMANAGER_BASE_READS[name]), phase)
        for name in wanted:
            if name not in SITEMANAGER_DETAIL_SOURCES:
                continue
            if not is_read_only(manifest_by_name.get(name, {})):
                self.skip(name, "readonly", "not marked read-only in the manifest; not run")
                continue
            args, reason = self.sitemanager_detail_args(name)
            if args is None:
                self.skip(name, "readonly", reason)
                continue
            await self.call(name, args, "readonly")

    def sitemanager_detail_args(self, name: str) -> tuple[dict[str, Any] | None, str]:
        source = SITEMANAGER_DETAIL_SOURCES[name]
        result = self.cache.by_tool.get(source)
        if not isinstance(result, dict) or result.get("success") is not True:
            return None, f"{source} did not succeed, so no argument could be taken from it"
        if source == "sitemanager_list_hosts":
            host_id = self.cache.id_from_tool(source, "hosts", ("id",))
            if not host_id:
                return None, "no host on the account"
            return {"host_id": host_id}, ""
        if source == "sitemanager_list_sdwan_configs":
            config_id = self.cache.id_from_tool(source, "configs", ("id",))
            if not config_id:
                return None, "no SD-WAN configuration on the account"
            return {"config_id": config_id}, ""
        for site in self.cache.items_from_tool(source, "sites"):
            host_id, site_id = site.get("host_id"), site.get("site_id")
            if host_id and site_id:
                return {"sites": [{"host_id": host_id, "site_id": site_id}], "metric_type": "5m", "period_limit": 1}, ""
        return None, "no site with both a host id and a site id on the account"

    async def run_previews(self) -> None:
        for tool in self.selected_tools():
            name = tool["name"]
            if is_read_only(tool):
                continue
            if is_meta_tool(name):
                # Batch cancel only withdraws this server's queued jobs; it never reaches
                # the controller, takes no confirm, and is covered by its unit tests.
                self.skip(name, "preview", "meta tool, not a controller write")
                continue
            tier = self.safety_tier(tool)
            if tier == "requires_approval":
                self.defer_approval(tool, "preview", "risky or destructive operation")
                continue
            args, reason = self.preview_args(name)
            if args is None:
                self.skip(name, "preview", reason)
                continue
            args["confirm"] = False
            await self.call(name, args, "preview")

    async def run_lifecycles(self) -> None:
        if self.server_key == "network":
            # Only objects this run creates; changes to the console's own settings run in approved.
            await self.lifecycle_network_dns()
            await self.lifecycle_network_client_group()
            await self.lifecycle_network_firewall_group()
        elif self.server_key == "access":
            await self.lifecycle_access_visitor()
        elif self.server_key == "innerspace":
            # Only objects this run creates; changes to the project's own objects run in approved.
            await self.lifecycle_innerspace_wall()
            await self.lifecycle_innerspace_attenuation_objects()
        elif self.server_key == "protect":
            await self.lifecycle_protect_alarm_rule()
            self.skip(
                "protect_create_liveview/protect_delete_liveview",
                "lifecycle",
                "Protect liveview API is validation-only",
            )

    async def run_approved(self) -> None:
        if self.server_key == "network":
            await self.run_lifecycles()
            await self.lifecycle_network_gateway_settings()
            await self.lifecycle_network_acl_rule()
            await self.lifecycle_network_ap_group()
            await self.lifecycle_network_network()
            await self.lifecycle_network_wlan()
            await self.lifecycle_network_port_profile()
            await self.lifecycle_network_firewall_policy()
            await self.lifecycle_network_oon_policy()
            await self.lifecycle_network_voucher()
            await self.lifecycle_network_traffic_route()
        elif self.server_key == "protect":
            await self.approved_protect_physical()
        elif self.server_key == "access":
            await self.approved_access_physical()
        elif self.server_key == "drive":
            await self.lifecycle_drive_nfs_connection()
        elif self.server_key == "innerspace":
            await self.run_lifecycles()
            await self.lifecycle_innerspace_wall_types()
            await self.lifecycle_innerspace_rename_plan()
            await self.lifecycle_innerspace_reorder_plans()
            await self.lifecycle_innerspace_floor_attenuation()
            await self.lifecycle_innerspace_attenuation_object_types()
            await self.lifecycle_innerspace_unit_and_scale()

    def skip(self, tool: str, phase: str, reason: str) -> None:
        self.report.records.append(SmokeRecord(tool=tool, phase=phase, status="skipped", error=reason))
        print(f"{self.server_key} {phase} skipped: {tool} - {reason}", flush=True)

    def defer_approval(self, tool: dict[str, Any], phase: str, reason: str) -> None:
        item = {
            "tool": tool["name"],
            "phase": phase,
            "reason": reason,
            "required": required_params(tool),
            "destructive": is_destructive(tool),
        }
        self.report.pending_approval.append(item)
        self.report.records.append(SmokeRecord(tool=tool["name"], phase=phase, status="pending_approval", summary=item))
        print(f"{self.server_key} {phase} pending approval: {tool['name']}", flush=True)

    def args_for_tool(self, name: str, required: list[str]) -> tuple[dict[str, Any] | None, str]:
        args: dict[str, Any] = {}
        for param in required:
            value = self.value_for_param(name, param)
            if value is None:
                return None, f"could not discover required argument {param}"
            args[param] = value
        return args, ""

    def value_for_param(self, name: str, param: str) -> Any:
        if name in READ_ARGUMENT_SOURCES and param in READ_ARGUMENT_SOURCES[name]:
            source, key = READ_ARGUMENT_SOURCES[name][param]
            result = self.cache.by_tool.get(source)
            return result.get(key) if isinstance(result, dict) and result.get("success") is True else None
        if param in {"mac_address", "client_mac"}:
            if name == "unifi_get_device_radio":
                return self.cache.device_mac("ap")
            return self.cache.client_mac() if "client" in name else self.cache.device_mac()
        if param in {"device_mac", "gateway_mac"}:
            if param == "gateway_mac":
                return self.cache.device_mac("gateway")
            # PDU-specific tools must target a PDU; the controller rejects other
            # device categories with a clear "not a Smart Power PDU" error.
            if "pdu" in name or "outlet" in name:
                return self.cache.device_mac("pdu", fallback=False)
            return self.cache.device_mac()
        if param == "ap_mac":
            return self.cache.device_mac("ap") or self.cache.device_mac("uap")
        if param == "ip_address":
            return self.cache.client_ip()
        if param == "plan_id":
            return self.cache.id_from_tool("innerspace_list_floor_plans", "floor_plans", ("id",))
        if param == "drive_id":
            return self.cache.id_from_tool("drive_list_shared_drives", "drives", ("id",))
        if param == "shared_drive_name":
            return self.drive_shared_drive_name()
        if param == "camera_id":
            return self.cache.id_from(("cameras",), ("id", "_id"))
        if param == "face_id":
            return self.cache.id_from(("faces",), ("id", "_id", "face_id", "uuid"))
        if param == "door_id":
            return self.cache.id_from(("doors",), ("id", "_id"))
        if param == "event_id":
            return self.cache.id_from(("events",), ("id", "_id", "event_id", "uuid"))
        if param == "credential_id":
            return self.cache.id_from(("credentials",), ("id", "_id", "credential_id", "uuid"))
        if param == "visitor_id":
            return self.cache.id_from(("visitors",), ("id", "_id", "visitor_id", "uuid"))
        if param == "policy_id":
            if "firewall" in name:
                return self.cache.id_from_tool("unifi_list_firewall_policies", "policies", ("id", "_id"))
            if "oon" in name:
                return self.cache.id_from_tool("unifi_list_oon_policies", "policies", ("id", "_id"))
            return self.cache.id_from_tool(
                "access_list_policies",
                "policies",
                ("id", "_id", "policy_id", "uuid"),
            ) or self.cache.id_from(("policies",), ("id", "_id", "policy_id", "uuid"))
        if param == "group_id":
            if "ap_group" in name:
                return self.cache.id_from_tool("unifi_list_ap_groups", "ap_groups", ("id", "_id"))
            if "client_group" in name:
                return self.cache.id_from_tool("unifi_list_client_groups", "groups", ("id", "_id"))
            if "firewall_group" in name:
                return self.cache.id_from_tool("unifi_list_firewall_groups", "groups", ("id", "_id"))
            if "usergroup" in name:
                return self.cache.id_from_tool("unifi_list_usergroups", "usergroups", ("id", "_id"))
            return self.cache.id_from(("groups",), ("id", "_id"))
        if param == "client_id":
            if "vpn_client" in name:
                return self.cache.id_from_tool("unifi_list_vpn_clients", "vpn_clients", ("_id", "id"))
            return self.cache.client_mac()
        if param == "device_id":
            return self.cache.device_mac()
        if param == "server_id":
            return self.cache.id_from_tool("unifi_list_vpn_servers", "vpn_servers", ("_id", "id"))
        if param == "rule_id":
            if "acl_rule" in name:
                return self.cache.id_from_tool("unifi_list_acl_rules", "rules", ("id", "_id"))
            if "qos_rule" in name:
                return self.cache.id_from_tool("unifi_list_qos_rules", "qos_rules", ("id", "_id"))
            return self.cache.id_from(("rules",), ("id", "_id"))
        collection_by_param = {
            "record_id": ("records",),
            "network_id": ("networks",),
            "wlan_id": ("wlans",),
            "route_id": ("traffic_routes",) if "traffic_route" in name else ("routes",),
            "port_forward_id": ("port_forwards", "rules"),
            "profile_id": ("profiles", "port_profiles"),
            "filter_id": ("filters", "content_filters"),
            "voucher_id": ("vouchers",),
            "liveview_id": ("liveviews",),
            "chime_id": ("chimes",),
            "light_id": ("lights",),
            "sensor_id": ("sensors",),
            "viewer_id": ("viewers",),
        }
        if param in collection_by_param:
            return self.cache.id_from(collection_by_param[param], ("id", "_id", "mac", "mac_address"))
        return None

    def preview_args(self, name: str) -> tuple[dict[str, Any] | None, str]:
        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        simple: dict[str, dict[str, Any]] = {
            "unifi_create_dns_record": {
                "record_data": {
                    "key": f"{RUN_PREFIX}-{stamp}.test",
                    "value": "192.0.2.123",
                    "record_type": "A",
                    "ttl": 60,
                }
            },
            "unifi_create_client_group": {"name": f"{RUN_PREFIX}-{stamp}", "members": []},
            "unifi_create_firewall_group": {
                "group_data": {
                    "name": f"{RUN_PREFIX}-{stamp}",
                    "group_type": "address-group",
                    "members": ["192.0.2.123"],
                },
            },
            "access_create_visitor": self.visitor_args(stamp),
            # Every parameter on this tool is optional, so no argument is
            # discoverable from the schema and the generic builder would call
            # it empty — which the tool rightly rejects. Name a field so the
            # preview still exercises the diff; run_previews forces
            # confirm=False, so nothing is written.
            "unifi_update_snmp_settings": {"enabled_v3": False},
        }
        if name in simple:
            return dict(simple[name]), ""
        if name == "unifi_update_gateway_settings":
            # Preview only (run_previews forces confirm=False): renders the
            # current-vs-proposed diff + the security warning. No write.
            return {"update_data": {"broadcast_ping": False}}, ""
        if name in {"unifi_set_client_ip_settings", "unifi_update_client"}:
            mac = self.cache.client_mac()
            if not mac:
                return None, "could not discover required argument mac_address"
            change = {"note": RUN_PREFIX} if name == "unifi_update_client" else {"local_dns_record_enabled": False}
            return {"mac_address": mac, **change}, ""
        if name == "unifi_update_route":
            route_id = self.value_for_param(name, "route_id")
            if not route_id:
                return None, "could not discover required argument route_id"
            return {"route_id": route_id, "enabled": True}, ""
        if name in PREVIEWED_UPDATES:
            param, proposal = PREVIEWED_UPDATES[name]
            target = self.value_for_param(name, param)
            if not target:
                return None, f"could not discover required argument {param}"
            return {param: target, **proposal}, ""
        if name == "unifi_update_traffic_route":
            routes = self.cache.items_from_tool("unifi_list_traffic_routes", "traffic_routes") or self.cache.items(
                "traffic_routes"
            )
            if not routes:
                return None, "could not discover required argument route_id"
            # INTERNET routes may target only explicit CLIENTs, so the
            # ALL_CLIENTS proposal below is only valid for the other route kinds.
            route_id = next(
                (
                    first_value(r, ("_id", "id"))
                    for r in routes
                    if str(r.get("matching_target", "")).upper() != "INTERNET"
                ),
                None,
            )
            if not route_id:
                return None, "only INTERNET traffic routes found; they reject an ALL_CLIENTS target"
            # Exercise a widened match field (target_devices) in preview. run_previews
            # forces confirm=False, so this only renders a current-vs-proposed diff and
            # runs the tool's client-side target_devices validation — nothing is written.
            return {"route_id": route_id, "target_devices": [{"type": "ALL_CLIENTS"}]}, ""
        if name == "unifi_update_usergroup":
            group_id = self.value_for_param(name, "group_id")
            if not group_id:
                return None, "could not discover required argument group_id"
            current_name = None
            for item in self.cache.items_from_tool("unifi_list_usergroups", "usergroups"):
                if first_value(item, ("id", "_id")) == group_id:
                    current_name = item.get("name")
                    break
            return {"group_id": group_id, "name": current_name or f"{RUN_PREFIX}-preview"}, ""
        if name == "protect_update_sensor_settings":
            return self.protect_sensor_settings_preview_args()
        if name == "protect_update_chime":
            return self.protect_chime_preview_args()
        if name == "protect_update_viewer":
            return self.protect_viewer_preview_args()
        if name == "protect_update_known_face":
            face = self.protect_known_face()
            if not face:
                return None, "could not discover required argument face_id"
            face_id = first_value(face, ("id", "_id", "face_id", "uuid"))
            current_name = face.get("name") or face.get("matched_name") or f"{RUN_PREFIX}-preview"
            return {"face_id": face_id, "fields": {"name": current_name}}, ""
        if name in DRIVE_PREVIEW_TOOLS:
            return self.drive_preview_args(name)
        if name == "protect_merge_known_faces":
            source, target = self.protect_known_face_pair()
            if not source or not target:
                return None, "could not discover two distinct face groups"
            source_id = first_value(source, ("id", "_id", "face_id", "uuid"))
            target_id = first_value(target, ("id", "_id", "face_id", "uuid"))
            return {"source_face_id": source_id, "target_face_id": target_id}, ""
        return self.args_for_tool(name, required_params(next(t for t in self.manifest["tools"] if t["name"] == name)))

    def drive_preview_args(self, name: str) -> tuple[dict[str, Any] | None, str]:
        """Arguments that preview a real change; run_previews forces confirm=False, so nothing is written."""
        if name == "drive_set_file_service":
            payload = self.cache.by_tool.get("drive_get_file_services", {})
            services = payload.get("data") if isinstance(payload, dict) else None
            enabled = services.get("nfs_enabled") if isinstance(services, dict) else None
            if not isinstance(enabled, bool):
                return None, "drive_get_file_services did not report whether NFS is on"
            return {"service": "nfs", "enabled": not enabled}, ""
        if name == "drive_create_shared_drive":
            pool = next(
                (
                    pool
                    for pool in self.cache.items_from_tool("drive_list_storage_pools", "pools")
                    if pool.get("id") and pool.get("initializing_status") == "successful"
                ),
                None,
            )
            if not pool:
                return None, "no initialized storage pool to preview a shared drive on"
            return {"name": DRIVE_SMOKE_SHARED_DRIVE, "storage_pool_id": str(pool["id"])}, ""
        if name == "drive_add_nfs_connection":
            drive_id = self.drive_nfs_drive_id()
            if not drive_id:
                return None, "no shared drive to grant"
            if DRIVE_SMOKE_NFS_CLIENT in self.drive_nfs_clients():
                return None, f"{DRIVE_SMOKE_NFS_CLIENT} already has an NFS connection"
            return {"client": DRIVE_SMOKE_NFS_CLIENT, "shared_drives": [{"id": drive_id, "permission": "ro"}]}, ""
        connection = next(iter(self.cache.items_from_tool("drive_list_nfs_connections", "connections")), None)
        if not connection or not connection.get("client"):
            return None, "no NFS connection to preview a change to"
        return {"client": connection["client"], "async_writes": not bool(connection.get("async_writes"))}, ""

    def drive_nfs_drive_id(self) -> str | None:
        """A drive NFS can export: a shared drive, not a personal one."""
        for drive in self.cache.items_from_tool("drive_list_shared_drives", "drives"):
            if drive.get("id") and drive.get("type") == "shared":
                return str(drive["id"])
        return None

    def drive_shared_drive_name(self) -> str | None:
        """The name of a shared drive, not a personal one: Drive lists snapshots by it."""
        for drive in self.cache.items_from_tool("drive_list_shared_drives", "drives"):
            if drive.get("name") and drive.get("type") == "shared":
                return str(drive["name"])
        return None

    def drive_nfs_clients(self) -> list[str]:
        return [
            str(entry.get("client"))
            for entry in self.cache.items_from_tool("drive_list_nfs_connections", "connections")
            if entry.get("client")
        ]

    def visitor_args(self, stamp: str) -> dict[str, Any]:
        start = (datetime.now(UTC) + timedelta(minutes=5)).replace(microsecond=0)
        end = start + timedelta(minutes=30)
        return {
            "name": f"{RUN_PREFIX}-{stamp}",
            "valid_from": start.isoformat().replace("+00:00", "Z"),
            "valid_until": end.isoformat().replace("+00:00", "Z"),
        }

    def protect_camera_id(self, prefer_ptz: bool = False) -> str | None:
        cameras = self.cache.items_from_tool("protect_list_cameras", "cameras") or self.cache.items("cameras")
        if prefer_ptz:
            for camera in cameras:
                if looks_ptz_capable(camera):
                    value = first_value(camera, ("id", "_id", "camera_id", "uuid"))
                    if value:
                        return str(value)
            return None
        for camera in cameras:
            value = first_value(camera, ("id", "_id", "camera_id", "uuid"))
            if value:
                return str(value)
        return None

    def protect_camera_scope_id(self) -> str | None:
        cameras = self.cache.items_from_tool("protect_list_cameras", "cameras") or self.cache.items("cameras")
        for camera in cameras:
            value = first_value(camera, ("mac", "mac_address", "id", "_id", "camera_id", "uuid"))
            if value:
                return str(value).replace(":", "").upper()
        return None

    def protect_preset_slot(self, camera_id: str) -> int | None:
        payload = self.cache.by_tool.get("protect_get_camera", {})
        detail = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(detail, dict):
            return None
        if str(first_value(detail, ("id", "_id", "camera_id", "uuid"))) not in ("", "None", camera_id):
            return None
        return find_int_by_key(detail, ("slot", "preset_slot", "presetSlot"))

    def protect_recording_enabled(self, camera_id: str) -> bool | None:
        payload = self.cache.by_tool.get("protect_get_camera", {})
        detail = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(detail, dict):
            return None
        if str(first_value(detail, ("id", "_id", "camera_id", "uuid"))) not in ("", "None", camera_id):
            return None
        mode = str(detail.get("recording_mode") or detail.get("recordingMode") or "").lower()
        if mode:
            return mode not in {"never", "disabled", "off"}
        value = detail.get("is_recording")
        return value if isinstance(value, bool) else None

    def protect_has_api_key(self) -> bool:
        cm = getattr(self, "connection_manager", None)
        if cm is None:
            return True
        return bool(getattr(cm, "has_api_key", True))

    def protect_sensor_settings_preview_args(self) -> tuple[dict[str, Any] | None, str]:
        if not self.protect_has_api_key():
            return None, "requires UNIFI_PROTECT_API_KEY (or UNIFI_API_KEY on the UNIFI_HOST console)"
        sensors = self.cache.items_from_tool("protect_list_sensors", "sensors") or self.cache.items("sensors")
        for sensor in sensors:
            sensor_id = first_value(sensor, ("id", "_id", "sensor_id", "uuid"))
            current_name = sensor.get("name")
            if sensor_id and current_name:
                return {"sensor_id": sensor_id, "settings": {"name": current_name}}, ""
        return None, "could not discover sensor with current name"

    def protect_chime_preview_args(self) -> tuple[dict[str, Any] | None, str]:
        chimes = self.cache.items_from_tool("protect_list_chimes", "chimes") or self.cache.items("chimes")
        for chime in chimes:
            chime_id = first_value(chime, ("id", "_id", "chime_id", "uuid"))
            if not chime_id:
                continue
            if self.protect_has_api_key():
                ring_settings = chime.get("ring_settings") or []
                if isinstance(ring_settings, dict):
                    ring_settings = list(ring_settings.values())
                iterable_ring_settings = ring_settings if isinstance(ring_settings, list) else []
                for setting in iterable_ring_settings:
                    if not isinstance(setting, dict):
                        continue
                    camera_id = first_value(setting, ("camera_id", "cameraId"))
                    volume = first_value(setting, ("volume",))
                    repeat_times = first_value(setting, ("repeat_times", "repeatTimes"))
                    if camera_id and volume is not None:
                        return {"chime_id": chime_id, "settings": {"camera_id": camera_id, "volume": volume}}, ""
                    if camera_id and repeat_times is not None:
                        return {
                            "chime_id": chime_id,
                            "settings": {"camera_id": camera_id, "repeat_times": repeat_times},
                        }, ""
            current_name = chime.get("name")
            if current_name:
                return {"chime_id": chime_id, "settings": {"name": current_name}}, ""
            volume = first_value(chime, ("volume",))
            if volume is not None:
                return {"chime_id": chime_id, "settings": {"volume": volume}}, ""
            repeat_times = first_value(chime, ("repeat_times", "repeatTimes"))
            if repeat_times is not None:
                return {"chime_id": chime_id, "settings": {"repeat_times": repeat_times}}, ""
        return None, "could not discover chime with safe current setting"

    def protect_viewer_preview_args(self) -> tuple[dict[str, Any] | None, str]:
        if not self.protect_has_api_key():
            return None, "requires UNIFI_PROTECT_API_KEY (or UNIFI_API_KEY on the UNIFI_HOST console)"
        viewers = self.cache.items_from_tool("protect_list_viewers", "viewers") or self.cache.items("viewers")
        for viewer in viewers:
            viewer_id = first_value(viewer, ("id", "_id", "viewer_id", "uuid"))
            current_name = viewer.get("name")
            if viewer_id and current_name:
                return {"viewer_id": viewer_id, "settings": {"name": current_name}}, ""
            liveview_id = first_value(viewer, ("liveview_id", "liveviewId", "liveview"))
            if viewer_id and liveview_id:
                return {"viewer_id": viewer_id, "settings": {"liveview_id": liveview_id}}, ""
        return None, "could not discover viewer with safe current setting"

    def protect_known_face(self) -> dict[str, Any] | None:
        for face in self.cache.items_from_tool("protect_list_known_faces", "faces") or self.cache.items("faces"):
            if first_value(face, ("id", "_id", "face_id", "uuid")):
                return face
        return None

    def protect_known_face_pair(self) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        faces = self.cache.items_from_tool("protect_list_known_faces", "faces") or self.cache.items("faces")
        source: dict[str, Any] | None = None
        source_id: Any = None
        for face in faces:
            face_id = first_value(face, ("id", "_id", "face_id", "uuid"))
            if not face_id:
                continue
            if source is None:
                source = face
                source_id = face_id
                continue
            if face_id != source_id:
                return source, face
        return None, None

    def firewall_zone_id(self, preferred_name: str) -> str | None:
        zones = self.cache.items_from_tool("unifi_list_firewall_zones", "zones")
        for zone in zones:
            if str(zone.get("name", "")).lower() == preferred_name.lower():
                value = first_value(zone, ("id", "_id", "zone_id"))
                if value:
                    return str(value)
        for zone in zones:
            value = first_value(zone, ("id", "_id", "zone_id"))
            if value:
                return str(value)
        return None

    def traffic_route_detail(self) -> dict[str, Any]:
        """Full route dict from the most recent unifi_get_traffic_route_details call."""
        payload = self.cache.by_tool.get("unifi_get_traffic_route_details", {})
        detail = payload.get("details") if isinstance(payload, dict) else None
        return detail if isinstance(detail, dict) else {}

    def record_check(self, tool: str, phase: str, ok: bool, detail: str) -> None:
        """Append a pass/fail verification record (a re-read content assertion).

        Unlike WLAN/AP-group updates, the traffic-route manager does not verify-
        after-write, so the lifecycle re-reads the route and records whether the
        change actually persisted/reverted. A failed record fails the run.
        """
        self.report.records.append(
            SmokeRecord(
                tool=tool,
                phase=phase,
                status="ok" if ok else "failed",
                success=ok,
                summary={"check": detail},
            )
        )
        print(f"{self.server_key} {phase} {'ok' if ok else 'failed'}: {tool} - {detail}", flush=True)

    async def lifecycle_network_dns(self) -> None:
        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        key = f"{RUN_PREFIX}-{stamp}.test"
        create = await self.call(
            "unifi_create_dns_record",
            {"record_data": {"key": key, "value": "192.0.2.123", "record_type": "A", "ttl": 60}, "confirm": True},
            "lifecycle:create",
        )
        record_id = create.summary.get("resource_id")
        if not record_id:
            self.skip("unifi_update_dns_record/unifi_delete_dns_record", "lifecycle", "DNS create did not return an id")
            return
        self.report.created_resources.append({"type": "dns_record", "id": record_id, "name": key})
        await self.call(
            "unifi_update_dns_record",
            {"record_id": record_id, "update_data": {"value": "192.0.2.124"}, "confirm": True},
            "lifecycle:update",
        )
        await self.call("unifi_get_dns_record_details", {"record_id": record_id}, "lifecycle:get")
        preview = await self.call(
            "unifi_delete_dns_record",
            {"record_id": record_id, "confirm": False},
            "lifecycle:preview-delete",
        )
        self.record_check(
            "unifi_delete_dns_record",
            "lifecycle:verify-preview",
            preview.success is True
            and preview.summary.get("action") == "delete"
            and preview.summary.get("resource_id") == record_id
            and "will_delete" in preview.summary.get("preview_keys", []),
            "delete preview identifies the disposable DNS record",
        )
        delete = await self.call(
            "unifi_delete_dns_record",
            {"record_id": record_id, "confirm": True},
            "lifecycle:delete",
        )
        if delete.success:
            self.report.cleaned_resources.append({"type": "dns_record", "id": record_id, "name": key})

    async def lifecycle_network_gateway_settings(self) -> None:
        """Apply -> re-read -> verify -> revert a field on the console's own gateway settings (approved only).

        Toggles ``broadcast_ping`` on the existing settings and reverts it, confirms
        the change persisted, asserts no sibling keys were dropped and the nested
        ``dns_verification`` object survived the partial update, then reverts. This
        exercises the full fetch-merge-put-verify path against the live controller.
        """
        import copy

        from unifi_network_mcp import runtime

        mgr = runtime.gateway_settings_manager
        before = copy.deepcopy(await mgr.get_gateway_settings())
        if not before:
            self.skip("unifi_update_gateway_settings", "lifecycle", "could not read current gateway settings")
            return

        field = "broadcast_ping"
        original = bool(before.get(field, False))
        target = not original

        apply_rec = await self.call(
            "unifi_update_gateway_settings",
            {"update_data": {field: target}, "confirm": True},
            "lifecycle:apply",
        )
        if not apply_rec.success:
            self.record_check(
                "unifi_update_gateway_settings", "lifecycle:apply", False, f"apply failed: {apply_rec.error}"
            )
            # The write may have landed even though apply reported failure (e.g. only
            # the verifying re-read failed). Put the field back so the gateway isn't left changed.
            try:
                current = await mgr.get_gateway_settings()
            except Exception:
                current = None
            if current is None or bool(current.get(field, False)) != original:
                revert_rec = await self.call(
                    "unifi_update_gateway_settings",
                    {"update_data": {field: original}, "confirm": True},
                    "lifecycle:revert",
                )
                self.record_check(
                    "unifi_update_gateway_settings",
                    "lifecycle:revert",
                    bool(revert_rec.success),
                    f"{field} restored to {original} after failed apply",
                )
            return

        after = copy.deepcopy(await mgr.get_gateway_settings())
        self.record_check(
            "unifi_update_gateway_settings",
            "lifecycle:verify-changed",
            after.get(field) == target,
            f"{field} {original} -> {target}",
        )

        # Sibling preservation: no keys dropped (incl. controller-only fields the
        # model never maps) and the nested dns_verification object is byte-identical.
        dropped = sorted(k for k in before if k != field and k not in after)
        dns_intact = after.get("dns_verification") == before.get("dns_verification")
        ok_siblings = not dropped and dns_intact
        self.record_check(
            "unifi_update_gateway_settings",
            "lifecycle:verify-siblings-preserved",
            ok_siblings,
            "no keys dropped; dns_verification intact" if ok_siblings else f"dropped={dropped} dns_intact={dns_intact}",
        )

        revert_rec = await self.call(
            "unifi_update_gateway_settings",
            {"update_data": {field: original}, "confirm": True},
            "lifecycle:revert",
        )
        restored = bool(revert_rec.success) and (await mgr.get_gateway_settings()).get(field) == original
        self.record_check(
            "unifi_update_gateway_settings", "lifecycle:revert", restored, f"{field} restored to {original}"
        )

    async def lifecycle_network_client_group(self) -> None:
        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        name = f"{RUN_PREFIX}-client-group-{stamp}"
        create = await self.call(
            "unifi_create_client_group",
            {"name": name, "members": [], "confirm": True},
            "lifecycle:create",
        )
        group_id = create.summary.get("resource_id")
        if not group_id:
            self.skip(
                "unifi_update_client_group/unifi_delete_client_group",
                "lifecycle",
                "client group create did not return an id",
            )
            return
        self.report.created_resources.append({"type": "client_group", "id": group_id, "name": name})
        await self.call(
            "unifi_update_client_group",
            {"group_id": group_id, "group_data": {"name": f"{name}-updated"}, "confirm": True},
            "lifecycle:update",
        )
        preview = await self.call(
            "unifi_delete_client_group",
            {"group_id": group_id, "confirm": False},
            "lifecycle:preview-delete",
        )
        self.record_check(
            "unifi_delete_client_group",
            "lifecycle:verify-preview",
            preview.success is True
            and preview.summary.get("action") == "delete"
            and preview.summary.get("resource_id") == group_id
            and "will_delete" in preview.summary.get("preview_keys", []),
            "delete preview identifies the disposable client group",
        )
        delete = await self.call(
            "unifi_delete_client_group",
            {"group_id": group_id, "confirm": True},
            "lifecycle:delete",
        )
        if delete.success:
            self.report.cleaned_resources.append({"type": "client_group", "id": group_id, "name": name})

    async def lifecycle_network_firewall_group(self) -> None:
        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        name = f"{RUN_PREFIX}-fw-group-{stamp}"
        create = await self.call(
            "unifi_create_firewall_group",
            {
                "group_data": {
                    "name": name,
                    "group_type": "address-group",
                    "members": ["192.0.2.123"],
                },
                "confirm": True,
            },
            "lifecycle:create",
        )
        group_id = create.summary.get("resource_id")
        if not group_id:
            self.skip(
                "unifi_update_firewall_group/unifi_delete_firewall_group",
                "lifecycle",
                "firewall group create did not return an id",
            )
            return
        self.report.created_resources.append({"type": "firewall_group", "id": group_id, "name": name})
        updated_name = f"{name}-updated"
        updated_members = ["192.0.2.124"]
        await self.call(
            "unifi_update_firewall_group",
            {
                "group_id": group_id,
                "update_data": {"name": updated_name, "members": updated_members},
                "confirm": True,
            },
            "lifecycle:update",
        )
        await self.call(
            "unifi_get_firewall_group_details",
            {"group_id": group_id},
            "lifecycle:get",
        )
        details_payload = self.cache.by_tool.get("unifi_get_firewall_group_details", {})
        details = details_payload.get("details") if isinstance(details_payload, dict) else None
        self.record_check(
            "unifi_update_firewall_group",
            "lifecycle:verify-update",
            isinstance(details, dict)
            and details.get("name") == updated_name
            and details.get("members") == updated_members
            and details.get("group_type") == "address-group",
            "name and members persisted; group_type preserved",
        )
        preview = await self.call(
            "unifi_delete_firewall_group",
            {"group_id": group_id, "confirm": False},
            "lifecycle:preview-delete",
        )
        self.record_check(
            "unifi_delete_firewall_group",
            "lifecycle:verify-preview",
            preview.success is True
            and preview.summary.get("action") == "delete"
            and preview.summary.get("resource_id") == group_id
            and "will_delete" in preview.summary.get("preview_keys", []),
            "delete preview identifies the disposable firewall group",
        )
        delete = await self.call(
            "unifi_delete_firewall_group",
            {"group_id": group_id, "confirm": True},
            "lifecycle:delete",
        )
        if delete.success:
            self.report.cleaned_resources.append({"type": "firewall_group", "id": group_id, "name": name})

    async def lifecycle_network_acl_rule(self) -> None:
        network_id = self.value_for_param("unifi_create_acl_rule", "network_id")
        if not network_id:
            self.skip("unifi_create_acl_rule/unifi_delete_acl_rule", "approved", "could not discover network_id")
            return

        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        name = f"{RUN_PREFIX}-acl-{stamp}"
        create = await self.call(
            "unifi_create_acl_rule",
            {
                "name": name,
                "acl_index": 65000,
                "action": "ALLOW",
                "network_id": network_id,
                "enabled": False,
                "source_macs": [],
                "destination_macs": [],
                "confirm": True,
            },
            "approved:create",
        )
        rule_id = create.summary.get("resource_id")
        if not rule_id:
            self.skip("unifi_delete_acl_rule", "approved", "ACL create did not return an id")
            return
        self.report.created_resources.append({"type": "acl_rule", "id": rule_id, "name": name})
        delete = await self.call("unifi_delete_acl_rule", {"rule_id": rule_id, "confirm": True}, "approved:delete")
        if delete.success:
            self.report.cleaned_resources.append({"type": "acl_rule", "id": rule_id, "name": name})

    async def lifecycle_network_ap_group(self) -> None:
        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        name = f"{RUN_PREFIX}-ap-group-{stamp}"
        create = await self.call(
            "unifi_create_ap_group",
            {"group_data": {"name": name, "device_macs": [], "wlan_group_ids": []}, "confirm": True},
            "approved:create",
        )
        group_id = create.summary.get("resource_id")
        if not group_id:
            self.skip("unifi_delete_ap_group", "approved", "AP group create did not return an id")
            return
        self.report.created_resources.append({"type": "ap_group", "id": group_id, "name": name})
        # Exercise update_ap_group: with verify-after-write, a silently dropped
        # change surfaces as a failed record instead of a phantom success.
        await self.call(
            "unifi_update_ap_group",
            {"group_id": group_id, "update_data": {"name": f"{name}-upd"}, "confirm": True},
            "approved:update",
        )
        delete = await self.call("unifi_delete_ap_group", {"group_id": group_id, "confirm": True}, "approved:delete")
        if delete.success:
            self.report.cleaned_resources.append({"type": "ap_group", "id": group_id, "name": name})

    async def lifecycle_network_network(self) -> None:
        networks = self.cache.items_from_tool("unifi_list_networks", "networks")
        used_vlans = {
            int(item["vlan"]) for item in networks if isinstance(item, dict) and str(item.get("vlan", "")).isdigit()
        }
        # UniFi reserves the top of the VLAN range (>=4010) for internal use and
        # rejects creates there with a detail-less api.err.InvalidValue; scan
        # below 4000 for a disposable ID.
        vlan = next((candidate for candidate in range(3999, 3899, -1) if candidate not in used_vlans), None)
        if vlan is None:
            self.skip("unifi_create_network/unifi_delete_network", "approved", "no disposable VLAN ID available")
            return

        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        name = f"{RUN_PREFIX}-network-{stamp}-{secrets.token_hex(4)}"
        create = await self.call(
            "unifi_create_network",
            {
                "network_data": {
                    "name": name,
                    "purpose": "vlan-only",
                    "vlan": vlan,
                    "vlan_enabled": True,
                    "enabled": False,
                },
                "confirm": True,
            },
            "approved:create",
        )
        network_id = create.summary.get("resource_id")
        if not network_id and create.summary.get("mutation_applied") is True:
            await self.call(
                "unifi_list_networks",
                {"search": name, "limit": 100},
                "approved:recover-created-id",
            )
            matches = [
                item
                for item in self.cache.items_from_tool("unifi_list_networks", "networks")
                if item.get("name") == name
            ]
            if len(matches) == 1:
                network_id = first_value(matches[0], ("_id", "id"))
        if not network_id:
            reason = "network create did not return or uniquely expose an id"
            if create.summary.get("mutation_applied") is True:
                self.record_check("unifi_delete_network", "approved:cleanup", False, reason)
            self.skip("unifi_delete_network", "approved", reason)
            return

        self.report.created_resources.append({"type": "network", "id": network_id, "name": name})
        try:
            if not create.success:
                self.record_check(
                    "unifi_create_network",
                    "approved:verify-create",
                    False,
                    "create applied but exact verification failed; cleaning up disposable network",
                )
                return
            update_name = f"{name}-upd"
            update = await self.call(
                "unifi_update_network",
                {"network_id": network_id, "update_data": {"name": update_name}, "confirm": True},
                "approved:update",
            )
            await self.call(
                "unifi_get_network_details",
                {"network_id": network_id},
                "approved:verify",
            )
            details_payload = self.cache.by_tool.get("unifi_get_network_details", {})
            details = details_payload.get("details", {}) if isinstance(details_payload, dict) else {}
            self.record_check(
                "unifi_update_network",
                "approved:verify-persisted",
                update.success is True
                and details.get("name") == update_name
                and details.get("enabled") is False
                and details.get("purpose") == "vlan-only"
                and str(details.get("vlan")) == str(vlan),
                f"name={update_name}, enabled=false, purpose=vlan-only, vlan={vlan} persisted",
            )
        finally:
            delete = await self.call(
                "unifi_delete_network",
                {"network_id": network_id, "confirm": True},
                "approved:delete",
            )
            if delete.success:
                self.report.cleaned_resources.append({"type": "network", "id": network_id, "name": name})

    async def lifecycle_network_wlan(self) -> None:
        ap_group_id = self.cache.id_from_tool("unifi_list_ap_groups", "ap_groups", ("_id", "id"))
        if not ap_group_id:
            self.skip("unifi_create_wlan/unifi_delete_wlan", "approved", "could not discover AP group id")
            return

        # SSIDs are capped at 32 bytes; use a compact stamp so the disposable
        # name stays inside the limit while remaining unique and recognizable.
        name = f"{RUN_PREFIX}-ssid-{datetime.now(UTC).strftime('%H%M%S')}-{secrets.token_hex(3)}"
        initial_schedule = [
            {
                "duration_minutes": 60,
                "name": "smoke window",
                "start_days_of_week": ["mon"],
                "start_hour": 1,
                "start_minute": 0,
            }
        ]
        updated_schedule = [
            {
                "duration_minutes": 90,
                "name": "smoke window updated",
                "start_days_of_week": ["tue", "thu"],
                "start_hour": 2,
                "start_minute": 15,
            }
        ]
        create = await self.call(
            "unifi_create_wlan",
            {
                "wlan_data": {
                    "name": name,
                    "security": "open",
                    "enabled": False,
                    "hide_ssid": True,
                    "ap_group_ids": [ap_group_id],
                    "ap_group_mode": "groups",
                    "schedule_enabled": True,
                    "schedule_reversed": True,
                    "schedule_with_duration": initial_schedule,
                },
                "confirm": True,
            },
            "approved:create",
        )
        wlan_id = create.summary.get("resource_id")
        if not wlan_id and create.summary.get("mutation_applied") is True:
            await self.call(
                "unifi_list_wlans",
                {"search": name, "limit": 100},
                "approved:recover-created-id",
            )
            matches = [
                item for item in self.cache.items_from_tool("unifi_list_wlans", "wlans") if item.get("name") == name
            ]
            if len(matches) == 1:
                wlan_id = first_value(matches[0], ("_id", "id"))
        if not wlan_id:
            reason = "WLAN create did not return or uniquely expose an id"
            if create.summary.get("mutation_applied") is True:
                self.record_check("unifi_delete_wlan", "approved:cleanup", False, reason)
            self.skip("unifi_delete_wlan", "approved", reason)
            return
        self.report.created_resources.append({"type": "wlan", "id": wlan_id, "name": name})
        try:
            if not create.success:
                self.record_check(
                    "unifi_create_wlan",
                    "approved:verify-create",
                    False,
                    "create applied but exact verification failed; cleaning up disposable WLAN",
                )
                return
            # Exercise update_wlan: the WLAN is created hidden, so flipping hide_ssid
            # is a real change. With verify-after-write a controller that silently
            # ignores the legacy /rest/wlanconf PUT now yields a failed record here.
            visibility_update = await self.call(
                "unifi_update_wlan",
                {"wlan_id": wlan_id, "update_data": {"hide_ssid": False}, "confirm": True},
                "approved:update",
            )
            # Exercise the manual min-rate coupling: a freshly created WLAN is in auto
            # rate mode, so a rate-only update persists only if the manager also flips
            # minrate_setting_preference=manual and enables the band. verify-after-write
            # turns a silent recompute into a failed record here.
            rate_update = await self.call(
                "unifi_update_wlan",
                {"wlan_id": wlan_id, "update_data": {"minrate_ng_data_rate_kbps": 6000}, "confirm": True},
                "approved:update",
            )
            schedule_update = await self.call(
                "unifi_update_wlan",
                {
                    "wlan_id": wlan_id,
                    "update_data": {
                        "schedule": ["mon-fri|0100-0700"],
                        "schedule_reversed": False,
                        "schedule_with_duration": updated_schedule,
                    },
                    "confirm": True,
                },
                "approved:update",
            )
            await self.call("unifi_get_wlan_details", {"wlan_id": wlan_id}, "approved:verify")
            details_payload = self.cache.by_tool.get("unifi_get_wlan_details", {})
            details = details_payload.get("details", {}) if isinstance(details_payload, dict) else {}
            self.record_check(
                "unifi_update_wlan",
                "approved:verify-persisted",
                visibility_update.success is True
                and rate_update.success is True
                and schedule_update.success is True
                and details.get("name") == name
                and details.get("enabled") is False
                and details.get("security") == "open"
                and details.get("hide_ssid") is False
                and details.get("minrate_ng_data_rate_kbps") == 6000
                and details.get("schedule_enabled") is True
                and details.get("schedule_reversed") is False
                and details.get("schedule") == ["mon-fri|0100-0700"]
                and details.get("schedule_with_duration") == updated_schedule,
                "name/security preserved; visibility, minrate, and non-default schedule fields persisted",
            )
        finally:
            delete = await self.call(
                "unifi_delete_wlan",
                {"wlan_id": wlan_id, "confirm": True},
                "approved:delete",
            )
            if delete.success:
                self.report.cleaned_resources.append({"type": "wlan", "id": wlan_id, "name": name})

    async def lifecycle_network_port_profile(self) -> None:
        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        name = f"{RUN_PREFIX}-port-profile-{stamp}"
        create = await self.call(
            "unifi_create_port_profile",
            {"name": name, "forward": "disabled", "poe_mode": "off", "confirm": True},
            "approved:create",
        )
        profile_id = create.summary.get("resource_id")
        if not profile_id:
            self.skip("unifi_delete_port_profile", "approved", "port profile create did not return an id")
            return
        self.report.created_resources.append({"type": "port_profile", "id": profile_id, "name": name})
        delete = await self.call(
            "unifi_delete_port_profile",
            {"profile_id": profile_id, "confirm": True},
            "approved:delete",
        )
        if delete.success:
            self.report.cleaned_resources.append({"type": "port_profile", "id": profile_id, "name": name})

    async def lifecycle_network_firewall_policy(self) -> None:
        source_zone = self.firewall_zone_id("Internal")
        destination_zone = self.firewall_zone_id("External")
        if not source_zone or not destination_zone:
            self.skip(
                "unifi_create_firewall_policy/unifi_delete_firewall_policy",
                "approved",
                "could not discover source/destination firewall zones",
            )
            return

        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        name = f"{RUN_PREFIX}-fw-policy-{stamp}"
        endpoint = {"matching_target": "ANY"}
        create = await self.call(
            "unifi_create_firewall_policy",
            {
                "policy_data": {
                    "name": name,
                    "action": "ALLOW",
                    "index": 65000,
                    "enabled": False,
                    "logging": False,
                    "protocol": "all",
                    "source": {**endpoint, "zone_id": source_zone},
                    "destination": {**endpoint, "zone_id": destination_zone},
                },
                "confirm": True,
            },
            "approved:create",
        )
        policy_id = create.summary.get("resource_id")
        if not policy_id:
            self.skip("unifi_delete_firewall_policy", "approved", "firewall policy create did not return an id")
            return
        self.report.created_resources.append({"type": "firewall_policy", "id": policy_id, "name": name})
        delete = await self.call(
            "unifi_delete_firewall_policy",
            {"policy_id": policy_id, "confirm": True},
            "approved:delete",
        )
        if delete.success:
            self.report.cleaned_resources.append({"type": "firewall_policy", "id": policy_id, "name": name})

    async def lifecycle_network_oon_policy(self) -> None:
        client_mac = self.cache.client_mac()
        if not client_mac:
            self.skip("unifi_create_oon_policy/unifi_delete_oon_policy", "approved", "could not discover client MAC")
            return

        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        name = f"{RUN_PREFIX}-oon-{stamp}"
        create = await self.call(
            "unifi_create_oon_policy",
            {
                "name": name,
                "target_type": "CLIENTS",
                "targets": [{"type": "MAC", "id": client_mac}],
                "enabled": False,
                "secure": {"internet_access_enabled": True, "apps": []},
                "confirm": True,
            },
            "approved:create",
        )
        policy_id = create.summary.get("resource_id")
        if not policy_id:
            self.skip("unifi_delete_oon_policy", "approved", "OON policy create did not return an id")
            return
        self.report.created_resources.append({"type": "oon_policy", "id": policy_id, "name": name})
        delete = await self.call(
            "unifi_delete_oon_policy", {"policy_id": policy_id, "confirm": True}, "approved:delete"
        )
        if delete.success:
            self.report.cleaned_resources.append({"type": "oon_policy", "id": policy_id, "name": name})

    async def lifecycle_network_voucher(self) -> None:
        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        note = f"{RUN_PREFIX}-voucher-{stamp}"
        create = await self.call(
            "unifi_create_voucher",
            {"expire_minutes": 10, "count": 1, "quota": 1, "note": note, "confirm": True},
            "approved:create",
        )
        voucher_id = create.summary.get("resource_id")
        if not voucher_id:
            await self.call("unifi_list_vouchers", {}, "approved:list")
            for voucher in self.cache.items_from_tool("unifi_list_vouchers", "vouchers"):
                if voucher.get("note") == note:
                    voucher_id = first_value(voucher, ("_id", "id", "voucher_id"))
                    break
        if not voucher_id:
            self.skip("unifi_revoke_voucher", "approved", "voucher create did not return an id")
            return
        self.report.created_resources.append({"type": "voucher", "id": voucher_id, "name": note})
        revoke = await self.call(
            "unifi_revoke_voucher",
            {"voucher_id": voucher_id, "confirm": True},
            "approved:delete",
        )
        if revoke.success:
            self.report.cleaned_resources.append({"type": "voucher", "id": voucher_id, "name": note})

    async def lifecycle_network_traffic_route(self) -> None:
        # Traffic routes can't be created via MCP (they require a VPN policy), so the
        # widened-update path (PR #377: target_devices/domains/ip_addresses/ip_ranges/
        # regions/next_hop) is exercised against an EXISTING route in a fully
        # reversible way: read current domains, append a throwaway non-resolving
        # domain, apply, re-read to prove it persisted, then revert to the original
        # list and re-read to prove it reverted. An operator can pin the target route
        # via UNIFI_SMOKE_TRAFFIC_ROUTE_ID; otherwise the first DOMAIN route is used.
        await self.call("unifi_list_traffic_routes", {}, "approved:seed")
        routes = self.cache.items_from_tool("unifi_list_traffic_routes", "traffic_routes") or self.cache.items(
            "traffic_routes"
        )
        pinned = os.environ.get("UNIFI_SMOKE_TRAFFIC_ROUTE_ID")
        route_id: Any = None
        if pinned:
            if not any(first_value(r, ("_id", "id")) == pinned for r in routes):
                self.skip("unifi_update_traffic_route", "approved", f"pinned route {pinned} not found")
                return
            route_id = pinned
        else:
            for r in routes:
                if str(r.get("matching_target", "")).upper() == "DOMAIN":
                    route_id = first_value(r, ("_id", "id"))
                    break
        if not route_id:
            self.skip("unifi_update_traffic_route", "approved", "no DOMAIN traffic route to exercise")
            return

        await self.call("unifi_get_traffic_route_details", {"route_id": route_id}, "approved:get")
        detail = self.traffic_route_detail()
        original_domains = detail.get("domains")
        if not isinstance(original_domains, list) or not original_domains:
            self.skip("unifi_update_traffic_route", "approved", "route has no domains list to exercise")
            return
        route_name = detail.get("description", route_id)

        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        # Use the IANA documentation domain (example.com) so the controller accepts it
        # as a valid domain — a reserved TLD like .invalid is rejected (api.err.InvalidDomain).
        probe_domain = f"{RUN_PREFIX}-{stamp}.example.com"
        new_domains = [*original_domains, {"domain": probe_domain, "ports": [], "port_ranges": []}]

        # Preview the widened-field change (confirm=False → no mutation).
        await self.call(
            "unifi_update_traffic_route",
            {"route_id": route_id, "domains": new_domains, "confirm": False},
            "approved:preview",
        )

        # Apply the reversible change.
        self.report.created_resources.append(
            {"type": "traffic_route_domain_probe", "id": route_id, "name": probe_domain}
        )
        await self.call(
            "unifi_update_traffic_route",
            {"route_id": route_id, "domains": new_domains, "confirm": True},
            "approved:update",
        )
        # Re-read and prove the probe domain persisted.
        await self.call("unifi_get_traffic_route_details", {"route_id": route_id}, "approved:verify")
        persisted = any(d.get("domain") == probe_domain for d in self.traffic_route_detail().get("domains", []))
        self.record_check(
            "unifi_update_traffic_route",
            "approved:verify",
            persisted,
            f"probe domain {probe_domain} present on '{route_name}' after update",
        )

        # Revert to the original domains list.
        await self.call(
            "unifi_update_traffic_route",
            {"route_id": route_id, "domains": original_domains, "confirm": True},
            "approved:revert",
        )
        await self.call("unifi_get_traffic_route_details", {"route_id": route_id}, "approved:verify-revert")
        reverted_domains = self.traffic_route_detail().get("domains", [])
        reverted = all(d.get("domain") != probe_domain for d in reverted_domains)
        self.record_check(
            "unifi_update_traffic_route",
            "approved:verify-revert",
            reverted,
            f"probe domain removed; '{route_name}' domains restored to {len(original_domains)} entries",
        )
        if reverted:
            self.report.cleaned_resources.append(
                {"type": "traffic_route_domain_probe", "id": route_id, "name": probe_domain}
            )

    async def lifecycle_protect_alarm_rule(self) -> None:
        if not self.cache.items_from_tool("protect_list_cameras", "cameras"):
            await self.call("protect_list_cameras", {}, "lifecycle:seed")

        camera_scope_id = self.protect_camera_scope_id()
        if not camera_scope_id:
            self.skip(
                "protect_alarm_create_rule/protect_alarm_delete_rule",
                "lifecycle",
                "could not discover camera scope id",
            )
            return

        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        title = f"{RUN_PREFIX}-alarm-{stamp}"
        updated_title = f"{title}-updated"
        body = {
            "title": title,
            "triggers": [
                {
                    "trigger_id": "protect:ai.nls",
                    "data": {
                        "nlsSentence": f"{RUN_PREFIX} validation token {stamp}",
                        "nlsThreshold": 50,
                    },
                }
            ],
            "actions": [
                {
                    "action_id": "protect:notify",
                    "data": {
                        "default_channels": ["push"],
                        "is_critical": False,
                        "receivers": ["ALL_ITEMS"],
                    },
                }
            ],
            "scope": {"mode": "include", "data": {"scope_all_cameras": [camera_scope_id]}},
        }

        create = await self.call("protect_alarm_create_rule", {"body": body, "confirm": True}, "lifecycle:create")
        rule_id = create.summary.get("resource_id")
        if not rule_id:
            self.skip(
                "protect_alarm_update_rule/protect_alarm_delete_rule",
                "lifecycle",
                "alarm rule create did not return an id",
            )
            return

        self.report.created_resources.append({"type": "protect_alarm_rule", "id": rule_id, "name": title})
        await self.call(
            "protect_alarm_update_rule",
            {"rule_id": rule_id, "fields": {"title": updated_title}, "confirm": True},
            "lifecycle:update",
        )
        await self.call("protect_alarm_get_rule", {"rule_id": rule_id}, "lifecycle:get")
        preview = await self.call(
            "protect_alarm_delete_rule",
            {"rule_id": rule_id, "confirm": False},
            "lifecycle:preview-delete",
        )
        self.record_check(
            "protect_alarm_delete_rule",
            "lifecycle:verify-preview",
            preview.success is True
            and preview.summary.get("action") == "delete"
            and preview.summary.get("resource_id") == rule_id
            and "will_delete" in preview.summary.get("preview_keys", []),
            "delete preview identifies the disposable alarm rule",
        )
        delete = await self.call(
            "protect_alarm_delete_rule",
            {"rule_id": rule_id, "confirm": True},
            "lifecycle:delete",
        )
        if delete.success:
            self.report.cleaned_resources.append({"type": "protect_alarm_rule", "id": rule_id, "name": title})

    async def approved_protect_physical(self) -> None:
        camera_id = self.protect_camera_id()
        if not camera_id:
            self.skip("protect approved camera operations", "approved", "could not discover camera_id")
            return

        ptz_camera_id = self.protect_camera_id(prefer_ptz=True)
        if ptz_camera_id:
            await self.call("protect_get_camera", {"camera_id": ptz_camera_id}, "approved:get")
            await self.call(
                "protect_ptz_move",
                {"camera_id": ptz_camera_id, "pan": 200, "tilt": 0, "duration_ms": 150, "confirm": True},
                "approved:physical",
            )
            await self.call(
                "protect_ptz_zoom",
                {"camera_id": ptz_camera_id, "zoom_speed": 0, "duration_ms": 0, "confirm": True},
                "approved:physical",
            )
            preset_slot = self.protect_preset_slot(ptz_camera_id)
            if preset_slot is not None:
                await self.call(
                    "protect_ptz_preset",
                    {"camera_id": ptz_camera_id, "preset_slot": preset_slot, "confirm": True},
                    "approved:physical",
                )
            else:
                self.skip("protect_ptz_preset", "approved", "no PTZ preset slot discovered")
        else:
            self.skip("protect_ptz_move/protect_ptz_preset", "approved", "no PTZ-capable camera discovered")

        await self.call("protect_get_camera", {"camera_id": camera_id}, "approved:get")
        enabled = self.protect_recording_enabled(camera_id)
        if enabled is None:
            enabled = True
        await self.call(
            "protect_toggle_recording",
            {"camera_id": camera_id, "enabled": enabled, "confirm": False},
            "approved:preview",
        )
        await self.call(
            "protect_toggle_recording",
            {"camera_id": camera_id, "enabled": enabled, "confirm": True},
            "approved:physical",
        )
        await self.call("protect_reboot_camera", {"camera_id": camera_id, "confirm": False}, "approved:preview")
        await self.call("protect_reboot_camera", {"camera_id": camera_id, "confirm": True}, "approved:physical")

    async def approved_access_physical(self) -> None:
        door_id = self.cache.id_from(("doors",), ("id", "_id", "door_id", "uuid"))
        if door_id:
            await self.call(
                "access_unlock_door", {"door_id": door_id, "duration": 2, "confirm": False}, "approved:preview"
            )
            await self.call(
                "access_unlock_door", {"door_id": door_id, "duration": 2, "confirm": True}, "approved:physical"
            )
            await self.call("access_lock_door", {"door_id": door_id, "confirm": False}, "approved:preview")
            await self.call("access_lock_door", {"door_id": door_id, "confirm": True}, "approved:physical")
        else:
            self.skip("access_unlock_door/access_lock_door", "approved", "could not discover door_id")

        device_id = self.cache.id_from(("devices",), ("id", "_id", "device_id", "uuid"))
        if device_id:
            await self.call("access_reboot_device", {"device_id": device_id, "confirm": False}, "approved:preview")
            await self.call("access_reboot_device", {"device_id": device_id, "confirm": True}, "approved:physical")
        else:
            self.skip("access_reboot_device", "approved", "could not discover device_id")

    async def lifecycle_drive_nfs_connection(self) -> None:
        """Add, change and remove one NFS client on a documentation address, read-only on one shared drive.

        Every other client must read back exactly as before. File services are
        never toggled here: turning one off disconnects real clients.
        """
        tool = "drive_add_nfs_connection"
        await self.call("drive_list_shared_drives", {}, "lifecycle:seed")
        drive_id = self.drive_nfs_drive_id()
        if not drive_id:
            self.skip(tool, "lifecycle", "no shared drive to grant")
            return
        listed = await self.call("drive_list_nfs_connections", {}, "lifecycle:before")
        if listed.success is not True:
            self.skip(tool, "lifecycle", "the NFS connection list could not be read")
            return
        before = {
            entry["client"]: entry
            for entry in self.cache.items_from_tool("drive_list_nfs_connections", "connections")
            if entry.get("client")
        }
        client = DRIVE_SMOKE_NFS_CLIENT
        if client in before:
            self.skip(tool, "lifecycle", f"{client} already has an NFS connection; remove it first")
            return
        grant = [{"id": drive_id, "permission": "ro"}]
        add = await self.call(tool, {"client": client, "shared_drives": grant, "confirm": True}, "lifecycle:create")
        if add.success is not True:
            return
        self.report.created_resources.append({"type": "nfs_connection", "id": client, "name": client})

        def others_unchanged() -> bool:
            now = {
                entry["client"]: entry
                for entry in self.cache.items_from_tool("drive_list_nfs_connections", "connections")
                if entry.get("client") and entry["client"] != client
            }
            return now == before

        def connection() -> dict[str, Any] | None:
            items = self.cache.items_from_tool("drive_list_nfs_connections", "connections")
            return next((entry for entry in items if entry.get("client") == client), None)

        await self.call("drive_list_nfs_connections", {}, "lifecycle:list")
        added = connection()
        self.record_check(
            tool,
            "lifecycle:verify-create",
            added is not None
            and [(g.get("id"), g.get("permission")) for g in added.get("shared_drives", [])] == [(drive_id, "ro")]
            and others_unchanged(),
            "the new client reads back read-only on one shared drive, and every other client is unchanged",
        )
        update = await self.call(
            "drive_update_nfs_connection", {"client": client, "async_writes": True, "confirm": True}, "lifecycle:update"
        )
        if update.success is True:
            await self.call("drive_list_nfs_connections", {}, "lifecycle:list")
            updated = connection()
            self.record_check(
                "drive_update_nfs_connection",
                "lifecycle:verify-update",
                updated is not None
                and updated.get("async_writes") is True
                and [(g.get("id"), g.get("permission")) for g in updated.get("shared_drives", [])] == [(drive_id, "ro")]
                and others_unchanged(),
                "async writes changed, the grant kept its permission, and every other client is unchanged",
            )
        preview = await self.call(
            "drive_remove_nfs_connection", {"client": client, "confirm": False}, "lifecycle:preview-delete"
        )
        self.record_check(
            "drive_remove_nfs_connection",
            "lifecycle:verify-preview",
            preview.success is True
            and preview.summary.get("action") == "delete"
            and preview.summary.get("resource_id") == client,
            "delete preview identifies the disposable NFS client",
        )
        remove = await self.call("drive_remove_nfs_connection", {"client": client, "confirm": True}, "lifecycle:delete")
        if remove.success is True:
            await self.call("drive_list_nfs_connections", {}, "lifecycle:verify-cleanup")
            gone = connection() is None and others_unchanged()
            self.record_check(
                "drive_remove_nfs_connection",
                "lifecycle:verify-cleanup-list",
                gone,
                "the disposable client is gone and every other client is unchanged",
            )
            if gone:
                self.report.cleaned_resources.append({"type": "nfs_connection", "id": client, "name": client})

    async def lifecycle_access_visitor(self) -> None:
        stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        args = self.visitor_args(stamp)
        create = await self.call("access_create_visitor", {**args, "confirm": True}, "lifecycle:create")
        visitor_id = create.summary.get("resource_id")
        if not visitor_id:
            self.skip("access_delete_visitor", "lifecycle", "visitor create did not return an id")
            return
        self.report.created_resources.append({"type": "visitor", "id": visitor_id, "name": args["name"]})
        await self.call("access_list_visitors", {}, "lifecycle:list")
        listed = any(
            str(visitor.get("id")) == visitor_id
            for visitor in self.cache.items_from_tool("access_list_visitors", "visitors")
        )
        self.record_check(
            "access_list_visitors",
            "lifecycle:verify-list",
            listed,
            "disposable visitor is visible in the Developer API family",
        )
        detail_call = await self.call(
            "access_get_visitor",
            {"visitor_id": visitor_id},
            "lifecycle:get",
        )
        detail_payload = self.cache.by_tool.get("access_get_visitor", {})
        detail = detail_payload.get("data", {}) if isinstance(detail_payload, dict) else {}
        fields_match = (
            detail_call.success is True
            and detail.get("id") == visitor_id
            and detail.get("name") == args["name"]
            and detail.get("valid_from") == args["valid_from"]
            and detail.get("valid_until") == args["valid_until"]
        )
        self.record_check(
            "access_get_visitor",
            "lifecycle:verify-fields",
            fields_match,
            "name and ISO-8601 validity fields round-trip through the Developer API",
        )
        preview = await self.call(
            "access_delete_visitor",
            {"visitor_id": visitor_id, "confirm": False},
            "lifecycle:preview-delete",
        )
        self.record_check(
            "access_delete_visitor",
            "lifecycle:verify-preview",
            preview.success is True
            and preview.summary.get("action") == "delete"
            and preview.summary.get("resource_id") == visitor_id
            and "will_delete" in preview.summary.get("preview_keys", []),
            "delete preview identifies the disposable visitor",
        )
        delete = await self.call(
            "access_delete_visitor",
            {"visitor_id": visitor_id, "confirm": True},
            "lifecycle:delete",
        )
        if delete.success:
            after = await self.call(
                "access_get_visitor",
                {"visitor_id": visitor_id},
                "lifecycle:verify-cleanup",
            )
            cancelled = after.success is True and after.summary.get("resource_status") == "cancelled"
            self.record_check(
                "access_delete_visitor",
                "lifecycle:verify-cleanup-status",
                cancelled,
                "Developer API DELETE revokes access and retains the visitor as cancelled history",
            )
            if cancelled:
                self.report.cleaned_resources.append({"type": "visitor", "id": visitor_id, "name": args["name"]})

    def innerspace_scratch_plan(self) -> str | None:
        """A plan whose map sits unshifted and unscaled, so frame coordinates are accepted on it.

        Only a scale read back as 1 and an offset of (0, 0) count: a scale or offset of None is absent or, for
        the scale, a y scale that differs from x, and the console refuses frame coordinates on either.
        """
        for plan in self.cache.items_from_tool("innerspace_list_floor_plans", "floor_plans"):
            scale, offset = plan.get("image_scale"), plan.get("image_offset")
            plain = (
                isinstance(scale, (int, float))
                and not isinstance(scale, bool)
                and scale == 1
                and isinstance(offset, (list, tuple))
                and list(offset) == [0, 0]
            )
            if plan.get("id") and plain and (plan.get("width_px") or 0) > 0 and (plan.get("height_px") or 0) > 0:
                return str(plan["id"])
        return None

    def innerspace_wall(self, plan_id: str, wall_id: str) -> dict[str, Any] | None:
        walls = (self.cache.by_tool.get("innerspace_list_walls") or {}).get("data", {}).get("walls") or []
        matches = [wall for wall in walls if wall.get("id") == wall_id and wall.get("plan_id") in (None, plan_id)]
        return matches[0] if matches else None

    def innerspace_created_ids(self, create_tool: str) -> list[Any]:
        """The ids the last call of ``create_tool`` named."""
        return (self.cache.by_tool.get(create_tool) or {}).get("created_ids") or []

    def innerspace_orphan_possible(self, create: SmokeRecord, create_tool: str, remove_tool: str, noun: str) -> bool:
        """A create that was sent, whose outcome is unknown and that named no id, may have left ``noun`` with
        nothing to remove it by: a failure for a person to check, not a skip.

        Sent means the result carries an outcome (``mutation_applied``) or the call itself failed in transit;
        a tool failure raised before sending (busy gate, app stopped) has no outcome and left nothing.
        """
        sent = "mutation_applied" in create.summary or create.status == "exception"
        if not sent or create.summary.get("mutation_applied") is not None or self.innerspace_created_ids(create_tool):
            return False
        self.record_check(
            remove_tool,
            "lifecycle",
            False,
            f"the create's outcome is unknown and it named no id: {noun} may be left on the plan; check it",
        )
        return True

    def innerspace_no_single_id(self, create: SmokeRecord, created: list[Any], remove_tool: str, noun: str) -> None:
        """A create that names no single id: a failure when it reported applied (something landed with no one id
        to remove it by), otherwise a skip (nothing landed that a remove could find)."""
        if create.summary.get("mutation_applied") is True:
            self.record_check(
                remove_tool,
                "lifecycle",
                False,
                f"the create reported applied but named {len(created)} ids: {noun} may be left on the plan; check it",
            )
        else:
            self.skip(remove_tool, "lifecycle", f"{noun} create named no single id")

    async def lifecycle_innerspace_wall(self) -> None:
        """Create, update and remove one short wall in a scratch region near a plan's top-left corner.

        Frame coordinates in metres, on a plan whose map is not shifted or scaled. The wall is removed again
        whenever its create named its id, whatever outcome it reported, also after a failed step.
        """
        plan_id = self.innerspace_scratch_plan()
        if plan_id is None:
            self.skip("innerspace_create_walls", "lifecycle", "no floor plan with an unshifted, unscaled map")
            return
        wall = {"x1": 0.1, "y1": 0.1, "x2": 0.6, "y2": 0.1, "variant": "drywall"}
        create_args = {"plan_id": plan_id, "walls": [wall], "unit": "metric"}
        preview = await self.call(
            "innerspace_create_walls", {**create_args, "confirm": False}, "lifecycle:preview-create"
        )
        self.record_check(
            "innerspace_create_walls",
            "lifecycle:verify-preview",
            preview.success is True and preview.summary.get("requires_confirmation") is True,
            "create preview sends nothing and asks for confirmation",
        )
        if preview.success is not True:
            return
        create = await self.call("innerspace_create_walls", {**create_args, "confirm": True}, "lifecycle:create")
        if self.innerspace_orphan_possible(create, "innerspace_create_walls", "innerspace_remove_walls", "a wall"):
            return
        created = self.innerspace_created_ids("innerspace_create_walls")
        if len(created) != 1:
            # Any single id the create named is removed below, even after "not applied": that rests on a read-back.
            self.innerspace_no_single_id(create, created, "innerspace_remove_walls", "a wall")
            return
        wall_id = str(created[0])
        self.report.created_resources.append({"type": "innerspace_wall", "id": wall_id, "plan_id": plan_id})
        try:
            if create.success is not True:
                return  # Unknown outcome: only the remove below runs.
            await self.call("innerspace_list_walls", {"plan_id": plan_id, "unit": "metric"}, "lifecycle:list")
            stored = self.innerspace_wall(plan_id, wall_id)
            self.record_check(
                "innerspace_list_walls",
                "lifecycle:verify-create",
                stored is not None
                and stored.get("variant") == "drywall"
                and all(abs((stored.get(key) or 0) - wall[key]) < 0.01 for key in ("x1", "y1", "x2", "y2")),
                "the created wall reads back at its frame position and material",
            )
            update = await self.call(
                "innerspace_update_walls",
                {"plan_id": plan_id, "walls": [{"id": wall_id, "variant": "glass"}], "unit": "metric", "confirm": True},
                "lifecycle:update",
            )
            await self.call("innerspace_list_walls", {"plan_id": plan_id, "unit": "metric"}, "lifecycle:list")
            stored = self.innerspace_wall(plan_id, wall_id)
            self.record_check(
                "innerspace_update_walls",
                "lifecycle:verify-update",
                update.success is True
                and update.summary.get("mutation_applied") is True
                and stored is not None
                and stored.get("variant") == "glass",
                "a variant-only update reads back and keeps the end points",
            )
        finally:
            remove = await self.call(
                "innerspace_remove_walls",
                {"plan_id": plan_id, "wall_ids": [wall_id], "confirm": True},
                "lifecycle:remove",
            )
            listed = await self.call(
                "innerspace_list_walls", {"plan_id": plan_id, "unit": "metric"}, "lifecycle:verify-cleanup"
            )
            # A list cut short at its limit can miss the wall, so only a complete list proves it gone.
            complete = self.innerspace_data("innerspace_list_walls").get("truncated") is False
            gone = (
                remove.success is True
                and listed.success is True
                and complete
                and self.innerspace_wall(plan_id, wall_id) is None
            )
            self.record_check("innerspace_remove_walls", "lifecycle:verify-cleanup", gone, "the wall is gone")
            if gone:
                self.report.cleaned_resources.append({"type": "innerspace_wall", "id": wall_id, "plan_id": plan_id})

    def innerspace_data(self, tool: str) -> dict[str, Any]:
        """The ``data`` of the tool's last result, or an empty dict."""
        data = (self.cache.by_tool.get(tool) or {}).get("data")
        return data if isinstance(data, dict) else {}

    def innerspace_type_attenuation(self, collection: str, key: str, type_id: str) -> float | None:
        """A type's attenuation in the last project read, or None."""
        for item in self.innerspace_data("innerspace_get_project").get(collection) or []:
            if isinstance(item, dict) and item.get("id") == type_id:
                value = item.get(key)
                return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
        return None

    def innerspace_user_type(self, collection: str, key: str) -> tuple[str, float] | None:
        """The first type in the last project read that does not override a built-in material."""
        for item in self.innerspace_data("innerspace_get_project").get(collection) or []:
            if not isinstance(item, dict) or not item.get("id") or item.get("isDeleted") is True:
                continue
            if item.get("overrides_variant") is not None or item.get("overridesVariant") is not None:
                continue
            value = self.innerspace_type_attenuation(collection, key, item["id"])
            if value is not None:
                return str(item["id"]), value
        return None

    async def innerspace_preview_create_only(self, tool: str, args: dict[str, Any], noun: str) -> None:
        """Preview a create that is never confirmed: no tool removes what it would make."""
        preview = await self.call(tool, {**args, "confirm": False}, "approved:preview-create")
        self.record_check(
            tool,
            "approved:verify-preview",
            preview.success is True and preview.summary.get("requires_confirmation") is True,
            "create preview sends nothing and asks for confirmation",
        )
        self.skip(tool, "approved", f"not confirmed: no tool removes a {noun}, so a created one would stay")

    async def innerspace_change_type(
        self, tool: str, id_arg: str, type_id: str, original: float, read: tuple[str, str], kind: str
    ) -> None:
        """Change a type's attenuation by 1 dB, read it back, and put it back whenever the change was sent."""
        changed = original + 1 if original + 1 <= 99 else original - 1
        hidden = {id_arg: type_id, "attenuation_db": CONSOLE_VALUE}
        preview = await self.call(
            tool,
            {id_arg: type_id, "attenuation_db": changed, "confirm": False},
            "approved:preview-update",
            report_args={**hidden, "confirm": False},
        )
        self.record_check(
            tool,
            "approved:verify-preview",
            preview.success is True and preview.summary.get("requires_confirmation") is True,
            "update preview sends nothing and asks for confirmation",
        )
        if preview.success is not True:
            return
        changed_entry = {"type": kind, "id": type_id, "changed": "attenuation_db"}
        self.report.created_resources.append(changed_entry)
        try:
            update = await self.call(
                tool,
                {id_arg: type_id, "attenuation_db": changed, "confirm": True},
                "approved:update",
                report_args={**hidden, "confirm": True},
            )
            await self.call("innerspace_get_project", {}, "approved:get")
            stored = self.innerspace_type_attenuation(*read, type_id)
            self.record_check(
                tool,
                "approved:verify-update",
                update.success is True and stored is not None and abs(stored - changed) < 1e-6,
                "the changed attenuation reads back",
            )
        finally:
            restore = await self.call(
                tool,
                {id_arg: type_id, "attenuation_db": original, "confirm": True},
                "approved:restore",
                report_args={**hidden, "confirm": True},
            )
            reread = await self.call("innerspace_get_project", {}, "approved:verify-restore")
            stored = self.innerspace_type_attenuation(*read, type_id)
            restored = (
                restore.success is True
                and reread.success is True
                and stored is not None
                and abs(stored - original) < 1e-6
            )
            self.record_check(tool, "approved:verify-restore", restored, "the type's attenuation is restored")
            if restored:
                self.report.cleaned_resources.append(changed_entry)

    async def lifecycle_innerspace_wall_types(self) -> None:
        """Preview a wall type create; change a user-defined wall type's attenuation and restore it.

        No tool removes a wall type, so the create is previewed and never confirmed. The update takes a
        type that does not override a built-in material.
        """
        await self.innerspace_preview_create_only(
            "innerspace_create_wall_type",
            {"name": f"{RUN_PREFIX}-wall-type", "attenuation_db": 10, "color": "#808080"},
            "wall type",
        )
        await self.call("innerspace_get_project", {}, "approved:get")
        found = self.innerspace_user_type("wall_types", "attenuation_db")
        if found is None:
            self.skip("innerspace_update_wall_type", "approved", "no user-defined wall type to change")
            return
        await self.innerspace_change_type(
            "innerspace_update_wall_type",
            "wall_type_id",
            *found,
            read=("wall_types", "attenuation_db"),
            kind="innerspace_wall_type",
        )

    def innerspace_plans(self) -> list[dict[str, Any]]:
        """The plans of the last project read, in the project's plan order."""
        plans = self.innerspace_data("innerspace_get_project").get("plans") or []
        return [plan for plan in plans if isinstance(plan, dict) and plan.get("id")]

    def innerspace_plan_title(self, plan_id: str) -> Any:
        return next((plan.get("title") for plan in self.innerspace_plans() if plan["id"] == plan_id), None)

    async def lifecycle_innerspace_rename_plan(self) -> None:
        """Rename one floor plan to its title plus a fixed suffix and back, reading the title back each time.

        The title is the user's: the report carries the plan id and whether the title came back, never a title.
        """
        tool = "innerspace_rename_floor_plan"
        await self.call("innerspace_get_project", {}, "approved:get")
        plan = next(
            (
                plan
                for plan in self.innerspace_plans()
                if isinstance(plan.get("title"), str)
                and 1 <= len(plan["title"]) <= 32
                and plan["title"].strip() == plan["title"]
            ),
            None,
        )
        if plan is None:
            self.skip(tool, "approved", "no floor plan with a title the rename tool accepts back")
            return
        plan_id, original = str(plan["id"]), plan["title"]
        renamed = original[: 32 - len(INNERSPACE_RENAME_SUFFIX)].rstrip() + INNERSPACE_RENAME_SUFFIX
        hidden = {"plan_id": plan_id, "title": CONSOLE_VALUE}
        preview = await self.call(
            tool,
            {"plan_id": plan_id, "title": renamed, "confirm": False},
            "approved:preview-update",
            report_args={**hidden, "confirm": False},
        )
        self.record_check(
            tool,
            "approved:verify-preview",
            preview.success is True and preview.summary.get("requires_confirmation") is True,
            "rename preview sends nothing and asks for confirmation",
        )
        if preview.success is not True:
            return
        changed_entry = {"type": "innerspace_floor_plan_title", "id": plan_id}
        self.report.created_resources.append(changed_entry)
        try:
            rename = await self.call(
                tool,
                {"plan_id": plan_id, "title": renamed, "confirm": True},
                "approved:update",
                report_args={**hidden, "confirm": True},
            )
            await self.call("innerspace_get_project", {}, "approved:get")
            self.record_check(
                tool,
                "approved:verify-update",
                rename.success is True and self.innerspace_plan_title(plan_id) == renamed,
                "the new title reads back",
            )
        finally:
            back = await self.call(
                tool,
                {"plan_id": plan_id, "title": original, "confirm": True},
                "approved:restore",
                report_args={**hidden, "confirm": True},
            )
            reread = await self.call("innerspace_get_project", {}, "approved:verify-restore")
            restored = (
                back.success is True and reread.success is True and self.innerspace_plan_title(plan_id) == original
            )
            self.record_check(tool, "approved:verify-restore", restored, "the original title is restored")
            if restored:
                self.report.cleaned_resources.append(changed_entry)

    async def lifecycle_innerspace_reorder_plans(self) -> None:
        """Swap the first two plans of one site in the plan order, read it back, and restore the order.

        The tool numbers the plans 1, 2, 3 ... in the order it is given, so the restore brings the stored order
        values back only when they already are 1 to N in plan order. Otherwise (a tie, a gap, a start other than
        1) the restore would renumber them, and neighbouring values stack floors for coverage, so the swap is
        only previewed. Should the values still differ afterwards, the entry stays in ``created_resources``
        marked ``left_changed`` instead of being cleaned.
        """
        tool = "innerspace_reorder_floor_plans"
        await self.call("innerspace_get_project", {}, "approved:get")
        plans = self.innerspace_plans()
        by_site: dict[Any, list[int]] = {}
        for index, plan in enumerate(plans):
            by_site.setdefault(plan.get("site_id"), []).append(index)
        pair = next((indices[:2] for indices in by_site.values() if len(indices) >= 2), None)
        if pair is None or any(
            isinstance(plan.get("ordering"), bool) or not isinstance(plan.get("ordering"), (int, float))
            for plan in plans
        ):
            self.skip(tool, "approved", "fewer than two floor plans on one site, or a plan without an order value")
            return
        original = [str(plan["id"]) for plan in plans]
        original_values = {str(plan["id"]): plan["ordering"] for plan in plans}
        swapped = list(original)
        first, second = pair
        swapped[first], swapped[second] = swapped[second], swapped[first]
        preview = await self.call(tool, {"plan_ids": swapped, "confirm": False}, "approved:preview-update")
        self.record_check(
            tool,
            "approved:verify-preview",
            preview.success is True and preview.summary.get("requires_confirmation") is True,
            "reorder preview sends nothing and asks for confirmation",
        )
        if preview.success is not True:
            return
        if any(original_values[plan_id] != index for index, plan_id in enumerate(original, start=1)):
            self.skip(
                tool,
                "approved",
                "stored order values are not 1 to N in plan order; the restore would renumber them, so only previewed",
            )
            return
        changed_entry = {"type": "innerspace_plan_order", "ids": [original[first], original[second]]}
        self.report.created_resources.append(changed_entry)
        try:
            reorder = await self.call(tool, {"plan_ids": swapped, "confirm": True}, "approved:update")
            await self.call("innerspace_get_project", {}, "approved:get")
            self.record_check(
                tool,
                "approved:verify-update",
                reorder.success is True and [plan["id"] for plan in self.innerspace_plans()] == swapped,
                "the swapped order reads back",
            )
        finally:
            back = await self.call(tool, {"plan_ids": original, "confirm": True}, "approved:restore")
            reread = await self.call("innerspace_get_project", {}, "approved:verify-restore")
            restored = (
                back.success is True
                and reread.success is True
                and [plan["id"] for plan in self.innerspace_plans()] == original
            )
            self.record_check(tool, "approved:verify-restore", restored, "the original plan order is restored")
            values = {str(plan["id"]): plan.get("ordering") for plan in self.innerspace_plans()}
            if restored and values == original_values:
                self.report.cleaned_resources.append(changed_entry)
            elif restored:
                changed_entry["left_changed"] = "ordering values renumbered from 1"

    async def innerspace_read_floor_attenuation(self, plan_id: str, phase: str) -> tuple[bool, Any]:
        """A fresh read of a floor's attenuation: no read tool returns it, so a preview does, sending nothing."""
        tool = "innerspace_set_floor_attenuation"
        record = await self.call(tool, {"plan_id": plan_id, "attenuation_db": None, "confirm": False}, phase)
        preview = (self.cache.by_tool.get(tool) or {}).get("preview")
        current = preview.get("current") if isinstance(preview, dict) else None
        if record.success is not True or not isinstance(current, dict) or "attenuation_db" not in current:
            return False, None
        return True, current["attenuation_db"]

    async def lifecycle_innerspace_floor_attenuation(self) -> None:
        """Set one floor's attenuation to another valid value (1 to 99 dB), read it back, and restore it."""
        tool = "innerspace_set_floor_attenuation"
        plan_id = self.cache.id_from_tool("innerspace_list_floor_plans", "floor_plans", ("id",))
        if not plan_id:
            self.skip(tool, "approved", "no floor plan")
            return
        known, original = await self.innerspace_read_floor_attenuation(plan_id, "approved:get")
        if not known:
            self.record_check(tool, "approved:get", False, "a preview shows the floor's current attenuation")
            return
        changed = INNERSPACE_FLOOR_DB[0] if original != INNERSPACE_FLOOR_DB[0] else INNERSPACE_FLOOR_DB[1]
        preview = await self.call(
            tool, {"plan_id": plan_id, "attenuation_db": changed, "confirm": False}, "approved:preview-update"
        )
        self.record_check(
            tool,
            "approved:verify-preview",
            preview.success is True and preview.summary.get("requires_confirmation") is True,
            "floor attenuation preview sends nothing and asks for confirmation",
        )
        if preview.success is not True:
            return
        changed_entry = {"type": "innerspace_floor_attenuation", "id": plan_id}
        self.report.created_resources.append(changed_entry)
        try:
            update = await self.call(
                tool, {"plan_id": plan_id, "attenuation_db": changed, "confirm": True}, "approved:update"
            )
            known, stored = await self.innerspace_read_floor_attenuation(plan_id, "approved:get")
            self.record_check(
                tool,
                "approved:verify-update",
                update.success is True and known and stored == changed,
                "the new floor attenuation reads back",
            )
        finally:
            back = await self.call(
                tool,
                {"plan_id": plan_id, "attenuation_db": original, "confirm": True},
                "approved:restore",
                report_args={"plan_id": plan_id, "attenuation_db": CONSOLE_VALUE, "confirm": True},
            )
            known, stored = await self.innerspace_read_floor_attenuation(plan_id, "approved:verify-restore")
            restored = back.success is True and known and stored == original
            self.record_check(tool, "approved:verify-restore", restored, "the original floor attenuation is restored")
            if restored:
                self.report.cleaned_resources.append(changed_entry)

    def innerspace_shape_listed(self, shape_id: str) -> bool:
        shapes = self.innerspace_data("innerspace_get_project").get("shapes") or []
        return any(isinstance(shape, dict) and shape.get("id") == shape_id for shape in shapes)

    async def lifecycle_innerspace_attenuation_objects(self) -> None:
        """Create, update and remove one small attenuation object below the wall lifecycle's scratch wall.

        Frame coordinates in metres on the wall lifecycle's plan. No read tool returns an object's kind, so
        the update is read back with a fresh preview of the same update, which must have nothing to change.
        The object is removed whenever its create named its id, whatever outcome it reported, also after a
        failed step.
        """
        create_tool, update_tool, remove_tool = (
            "innerspace_create_attenuation_objects",
            "innerspace_update_attenuation_objects",
            "innerspace_remove_attenuation_objects",
        )
        plan_id = self.innerspace_scratch_plan()
        if plan_id is None:
            self.skip(create_tool, "lifecycle", "no floor plan with an unshifted, unscaled map")
            return
        corners = [(0.1, 0.2), (0.4, 0.2), (0.4, 0.5), (0.1, 0.5), (0.1, 0.2)]
        square = {"points": [{"x": x, "y": y} for x, y in corners], "variant": "shelf_small"}
        create_args = {"plan_id": plan_id, "objects": [square], "unit": "metric"}
        preview = await self.call(create_tool, {**create_args, "confirm": False}, "lifecycle:preview-create")
        self.record_check(
            create_tool,
            "lifecycle:verify-preview",
            preview.success is True and preview.summary.get("requires_confirmation") is True,
            "create preview sends nothing and asks for confirmation",
        )
        if preview.success is not True:
            return
        create = await self.call(create_tool, {**create_args, "confirm": True}, "lifecycle:create")
        if self.innerspace_orphan_possible(create, create_tool, remove_tool, "an attenuation object"):
            return
        created = self.innerspace_created_ids(create_tool)
        if len(created) != 1:
            # Any single id the create named is removed below, even after "not applied": that rests on a read-back.
            self.innerspace_no_single_id(create, created, remove_tool, "an attenuation object")
            return
        object_id = str(created[0])
        entry = {"type": "innerspace_attenuation_object", "id": object_id, "plan_id": plan_id}
        self.report.created_resources.append(entry)
        try:
            if create.success is not True:
                return  # Unknown outcome: only the remove below runs.
            listed = await self.call("innerspace_get_project", {"include_shapes": True}, "lifecycle:list")
            self.record_check(
                create_tool,
                "lifecycle:verify-create",
                listed.success is True and self.innerspace_shape_listed(object_id),
                "the created object is listed on the project",
            )
            update_args = {
                "plan_id": plan_id,
                "objects": [{"id": object_id, "variant": "server_rack"}],
                "unit": "metric",
            }
            preview = await self.call(update_tool, {**update_args, "confirm": False}, "lifecycle:preview-update")
            self.record_check(
                update_tool,
                "lifecycle:verify-preview",
                preview.success is True and preview.summary.get("requires_confirmation") is True,
                "update preview sends nothing and asks for confirmation",
            )
            update = await self.call(update_tool, {**update_args, "confirm": True}, "lifecycle:update")
            reread = await self.call(update_tool, {**update_args, "confirm": False}, "lifecycle:get")
            settled = ((self.cache.by_tool.get(update_tool) or {}).get("preview") or {}).get("no_op") is True
            self.record_check(
                update_tool,
                "lifecycle:verify-update",
                update.success is True and reread.success is True and settled,
                "a fresh preview of the same update has nothing left to change",
            )
        finally:
            remove = await self.call(
                remove_tool, {"plan_id": plan_id, "object_ids": [object_id], "confirm": True}, "lifecycle:remove"
            )
            listed = await self.call("innerspace_get_project", {"include_shapes": True}, "lifecycle:verify-cleanup")
            complete = self.innerspace_data("innerspace_get_project").get("truncated") is not True
            gone = (
                remove.success is True
                and listed.success is True
                and complete
                and not self.innerspace_shape_listed(object_id)
            )
            self.record_check(remove_tool, "lifecycle:verify-cleanup", gone, "the attenuation object is gone")
            if gone:
                self.report.cleaned_resources.append(entry)

    async def lifecycle_innerspace_attenuation_object_types(self) -> None:
        """Preview an attenuation-object type create; change a user-defined type's attenuation and restore it.

        No tool removes an attenuation-object type, so the create is previewed and never confirmed. The update
        takes a type that does not override a built-in kind.
        """
        await self.innerspace_preview_create_only(
            "innerspace_create_attenuation_object_type",
            {"name": f"{RUN_PREFIX}-object-type", "attenuation_db": 10, "color": "#808080"},
            "attenuation-object type",
        )
        await self.call("innerspace_get_project", {}, "approved:get")
        found = self.innerspace_user_type("attenuation_object_types", "attenuation")
        if found is None:
            self.skip(
                "innerspace_update_attenuation_object_type", "approved", "no user-defined attenuation-object type"
            )
            return
        await self.innerspace_change_type(
            "innerspace_update_attenuation_object_type",
            "attenuation_object_type_id",
            *found,
            read=("attenuation_object_types", "attenuation"),
            kind="innerspace_attenuation_object_type",
        )

    def innerspace_plan_scale(self, plan_id: str) -> float | None:
        """The plan's plan units per project unit in the last floor plan list, or None."""
        for plan in self.cache.items_from_tool("innerspace_list_floor_plans", "floor_plans"):
            if plan.get("id") == plan_id:
                value = plan.get("scale_per_unit")
                return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
        return None

    def innerspace_scale_restore(self, plan_id: str) -> dict[str, Any] | None:
        """The plan's current scale line from the last scale preview, as arguments that set it again."""
        preview = (self.cache.by_tool.get("innerspace_set_plan_scale") or {}).get("preview")
        current = preview.get("current") if isinstance(preview, dict) else None
        line = current.get("line") if isinstance(current, dict) else None
        if not isinstance(line, dict):
            return None
        values = {key: line.get(key) for key in ("x1", "y1", "x2", "y2")} | {"length": current.get("length")}
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in values.values()):
            return None
        if values["length"] <= 0:
            return None
        return {"plan_id": plan_id, **values, "unit": "imperial", "coordinates": "plan_units"}

    async def lifecycle_innerspace_unit_and_scale(self) -> None:
        """Replace the scratch plan's scale line on an imperial project, then restore the scale and the unit.

        A metric project is set to imperial first. The new line runs 100 plan units, (0, 0)-(100, 0), and is
        10 ft long, so the plan reads back 10 plan units per foot only when the scale goes out in metres with
        the positions in plan units, whatever the project unit. The original line (plan units) and its exact
        length (feet) come from the replace's own preview. The scale and then the unit are restored
        whenever their change was sent, and both are read back. Approved phase only: the replace is
        destructive, and devices on the plan shift on the image until the scale is restored.
        """
        unit_tool, scale_tool = "innerspace_set_project_unit", "innerspace_set_plan_scale"
        plan_id = self.innerspace_scratch_plan()
        if plan_id is None:
            self.skip(scale_tool, "approved", "no floor plan with an unshifted, unscaled map")
            return
        project = await self.call("innerspace_get_project", {}, "approved:get")
        plans = await self.call("innerspace_list_floor_plans", {}, "approved:get")
        original_unit = self.innerspace_data("innerspace_get_project").get("unit")
        original_scale = self.innerspace_plan_scale(plan_id)
        if (
            project.success is not True
            or plans.success is not True
            or original_unit not in ("metric", "imperial")
            or original_scale is None
        ):
            self.skip(scale_tool, "approved", "could not read the project unit and the plan's scale")
            return
        switch = original_unit == "metric"
        unit_entry = {"type": "innerspace_project_unit", "changed": "unit"}
        scale_entry = {"type": "innerspace_plan_scale", "plan_id": plan_id}
        if switch:
            preview = await self.call(unit_tool, {"unit": "imperial", "confirm": False}, "approved:preview-update")
            self.record_check(
                unit_tool,
                "approved:verify-preview",
                preview.success is True and preview.summary.get("requires_confirmation") is True,
                "unit preview sends nothing and asks for confirmation",
            )
            if preview.success is not True:
                return
            self.report.created_resources.append(unit_entry)
        scale_restore: SmokeRecord | None = None
        try:
            if switch:
                update = await self.call(unit_tool, {"unit": "imperial", "confirm": True}, "approved:update")
                reread = await self.call("innerspace_get_project", {}, "approved:get")
                imperial = (
                    update.success is True
                    and reread.success is True
                    and self.innerspace_data("innerspace_get_project").get("unit") == "imperial"
                )
                self.record_check(unit_tool, "approved:verify-update", imperial, "the project reads back imperial")
                if not imperial:
                    return
            line = {"plan_id": plan_id, "x1": 0.0, "y1": 0.0, "x2": 100.0, "y2": 0.0, "length": 10.0}
            line |= {"unit": "imperial", "coordinates": "plan_units"}
            preview = await self.call(scale_tool, {**line, "confirm": False}, "approved:preview-update")
            restore = self.innerspace_scale_restore(plan_id)
            self.record_check(
                scale_tool,
                "approved:verify-preview",
                preview.success is True
                and preview.summary.get("requires_confirmation") is True
                and restore is not None,
                "scale preview sends nothing, asks for confirmation and shows the current line and length",
            )
            if preview.success is not True or restore is None:
                return
            self.report.created_resources.append(scale_entry)
            try:
                replace = await self.call(scale_tool, {**line, "confirm": True}, "approved:update")
                reread = await self.call("innerspace_list_floor_plans", {}, "approved:get")
                stored = self.innerspace_plan_scale(plan_id)
                self.record_check(
                    scale_tool,
                    "approved:verify-imperial-scale",
                    replace.success is True
                    and reread.success is True
                    and stored is not None
                    and abs(stored - 10) < 1e-3,
                    "on an imperial project, 100 plan units over 10 ft read back as 10 plan units per foot",
                )
            finally:
                hidden = {key: CONSOLE_VALUE for key in ("x1", "y1", "x2", "y2", "length")}
                scale_restore = await self.call(
                    scale_tool,
                    {**restore, "confirm": True},
                    "approved:restore",
                    report_args={**restore, **hidden, "confirm": True},
                )
        finally:
            unit_restore = None
            if switch:
                unit_restore = await self.call(unit_tool, {"unit": original_unit, "confirm": True}, "approved:restore")
            project = await self.call("innerspace_get_project", {}, "approved:verify-restore")
            plans = await self.call("innerspace_list_floor_plans", {}, "approved:verify-restore")
            unit_back = (
                project.success is True and self.innerspace_data("innerspace_get_project").get("unit") == original_unit
            )
            if unit_restore is not None:
                restored = unit_restore.success is True and unit_back
                self.record_check(
                    unit_tool, "approved:verify-restore", restored, "the original project unit is restored"
                )
                if restored:
                    self.report.cleaned_resources.append(unit_entry)
            if scale_restore is not None:
                stored = self.innerspace_plan_scale(plan_id)
                restored = (
                    scale_restore.success is True
                    and plans.success is True
                    and unit_back
                    and stored is not None
                    # The restore sends the stored length exactly; only float noise may remain.
                    and abs(stored - original_scale) <= 1e-6 * abs(original_scale)
                )
                self.record_check(
                    scale_tool, "approved:verify-restore", restored, "the original plan scale is restored exactly"
                )
                if restored:
                    self.report.cleaned_resources.append(scale_entry)


def summarize_payload(data: dict[str, Any]) -> dict[str, Any]:
    summary: dict[str, Any] = {}
    for key in (
        "success",
        "count",
        "site",
        "message",
        "requires_confirmation",
        "mutation_applied",
        "partial_success",
        "action",
        "resource_type",
        "resource_name",
        "summary_mode",
        "history_seconds",
        "omitted_sections",
        "returned_count",
        "total_count",
        "limit",
        "offset",
        "next_offset",
        "has_more",
    ):
        if key in data:
            summary[key] = data[key]
    resource_id = find_resource_id(data)
    if resource_id:
        summary["resource_id"] = resource_id
    resource_status = find_resource_status(data)
    if resource_status:
        summary["resource_status"] = resource_status
    for collection, items in collection_items(data).items():
        summary[f"{collection}_count"] = len(items)
    preview = data.get("preview")
    if isinstance(preview, dict):
        summary["preview_keys"] = sorted(preview)
    if "error" in data:
        summary["error"] = data["error"]
    if "_meta" in data:
        summary["_meta"] = data["_meta"]
    return summary


def find_resource_status(data: Any) -> str | None:
    """Find a bounded scalar resource status in a nested tool response."""
    if isinstance(data, dict):
        status = data.get("status")
        if isinstance(status, (str, int)):
            return str(status).lower()
        for key in ("details", "data", "result"):
            value = find_resource_status(data.get(key))
            if value:
                return value
    return None


def find_resource_id(data: Any) -> str | None:
    if isinstance(data, dict):
        for key in (
            "resource_id",
            "id",
            "_id",
            "record_id",
            "group_id",
            "rule_id",
            "policy_id",
            "profile_id",
            "voucher_id",
            "visitor_id",
            "network_id",
            "wlan_id",
            "client_id",
            "server_id",
            "vpn_id",
            "liveview_id",
        ):
            value = data.get(key)
            if value:
                return str(value)
        for key in (
            "details",
            "details_after_attempt",
            "group",
            "policy",
            "profile",
            "rule",
            "data",
            "result",
        ):
            value = find_resource_id(data.get(key))
            if value:
                return value
    elif isinstance(data, list):
        for item in data:
            value = find_resource_id(item)
            if value:
                return value
    return None


def write_setup_report(server_key: str, args: argparse.Namespace, status: str, reason: str) -> Path:
    """Write a report holding a single setup record, for a target that never started."""
    started = datetime.now(UTC).isoformat()
    report = SmokeReport(server=server_key, started_at=started, finished_at=started, connected=False)
    success = False if status == "failed" else None
    report.records.append(SmokeRecord(tool="__setup__", phase="setup", status=status, success=success, error=reason))
    stamp = started.replace(":", "").replace("+0000", "Z")
    path = REPO_ROOT / args.report_dir / f"{server_key}-{stamp}.json"
    write_json(path, asdict(report))
    print(f"{server_key} setup {status}: {reason}", flush=True)
    print(f"\nReport: {path}", flush=True)
    return path


async def run_one(args: argparse.Namespace) -> int:
    if args.server == "sitemanager":
        # Decide before any server import: an absent key is a skip with no
        # initialization, provider invocation or request.
        configure_environment()
        state, reason = sitemanager_credential_state()
        if state == "absent":
            write_setup_report(args.server, args, "skipped_no_credentials", reason)
            return 0
        if state == "failed":
            write_setup_report(args.server, args, "failed", reason)
            return 1
    runner = LiveSmokeRunner(args.server, args)
    try:
        await runner.setup()
        await runner.run()
    except SiteManagerSetupError:
        pass  # Recorded as a failed setup record; the report below carries it.
    finally:
        runner.report.finished_at = datetime.now(UTC).isoformat()
        try:
            await runner.close()
        except Exception as exc:
            runner.report.records.append(
                SmokeRecord(
                    tool="__cleanup__",
                    phase="cleanup",
                    status="failed",
                    success=False,
                    error=f"Live smoke cleanup failed: {exc}",
                )
            )
        finally:
            report_dir = REPO_ROOT / args.report_dir
            stamp = runner.report.started_at.replace(":", "").replace("+0000", "Z")
            path = report_dir / f"{runner.server_key}-{stamp}.json"
            write_json(path, asdict(runner.report))
            print(f"\nReport: {path}", flush=True)
    failed = [record for record in runner.report.records if record.status in {"failed", "exception"}]
    return 1 if failed else 0


###############################################################################
# Phase: api-actions
#
# Manual-only phase. Spins up the unifi-api-server service locally against a tmp DB,
# registers each .env-configured controller via POST /v1/controllers, exercises
# a sample of read-only tools via POST /v1/actions/{tool_name}, and compares
# each response against the most recent MCP-direct baseline under
# live-smoke-results/. Tears down the server and removes the tmp DB on exit.
#
# This phase is intentionally NOT wired into CI: it requires real controllers
# and the unifi-api-server package, and is meant as a Phase 2 release-readiness gate.
###############################################################################


# Sample of read-only tools exercised through the action endpoint. Each entry
# pairs a product (matching controller.product_kinds) with a tool name and
# the args dict the action endpoint expects (per Phase 2 dispatcher: args are
# the tool's actual parameters, NOT a {"args": ...} wrapper).
API_ACTIONS_SAMPLE: list[tuple[str, str, dict[str, Any]]] = [
    ("network", "unifi_list_clients", {}),
    ("network", "unifi_list_devices", {}),
    ("protect", "protect_list_cameras", {}),
    ("protect", "protect_list_lights", {}),
    ("access", "access_list_doors", {}),
    ("access", "access_list_users", {}),
    ("access", "access_list_visitors", {}),
    # Drive: every read action. drive_get_shared_drive and drive_list_snapshots
    # need a live id or name, so they are exercised separately
    # (API_ACTION_DERIVED_READS).
    ("drive", "drive_get_system_info", {}),
    ("drive", "drive_list_logs", {"limit": 10}),
    ("drive", "drive_list_storage_pools", {}),
    ("drive", "drive_get_storage_usage", {}),
    ("drive", "drive_list_disks", {"include_empty": True}),
    ("drive", "drive_get_network_throughput", {}),
    ("drive", "drive_get_fan_profile", {}),
    ("drive", "drive_get_disk_stats", {"hours": 1}),
    ("drive", "drive_list_shared_drives", {}),
    ("drive", "drive_get_snapshot_overview", {}),
    ("drive", "drive_get_file_services", {}),
    ("drive", "drive_get_smb_advanced_settings", {}),
    ("drive", "drive_get_rsync_settings", {}),
    ("drive", "drive_list_nfs_connections", {}),
    ("drive", "drive_list_users", {}),
    ("drive", "drive_list_groups", {}),
]

# Read actions whose argument comes from an earlier sampled read:
# (product, tool, seed tool, argument name). With nothing to read (a NAS with
# no shared drive) the read is recorded as skipped, not failed.
API_ACTION_DERIVED_READS: list[tuple[str, str, str, str]] = [
    ("drive", "drive_get_shared_drive", "drive_list_shared_drives", "drive_id"),
    ("drive", "drive_list_snapshots", "drive_get_snapshot_overview", "shared_drive_name"),
]

# The key a derived read's argument is taken from in its seed's data, when it is
# not a listed item's "id". "collection.field" reads the field of the items in a
# detail's collection: snapshots are listed by shared drive name, and only the
# snapshot overview's shared drives are sure to be shared (the shared drive list
# also holds personal drives).
API_ACTION_DERIVED_SEED_KEYS: dict[str, str] = {
    "drive_list_snapshots": "shared_drives.shared_drive_name",
}

# Non-default, read-only probes derive a guaranteed match from the corresponding
# default read. A missing seed is inconclusive and therefore cannot make this
# release-readiness phase green.
API_ACTION_READ_CONTRACT_PROBES: list[tuple[str, str]] = [
    ("network", "unifi_list_clients"),
]

API_ACTION_SENTINELS: dict[str, str] = {
    "network": "unifi_list_clients",
    "protect": "protect_list_cameras",
    "access": "access_list_doors",
    "drive": "drive_list_storage_pools",
}

API_CONFIRMATION_PREVIEW_CONTROLS: dict[str, tuple[str, dict[str, Any]]] = {
    "network": ("unifi_reboot_device", {"mac_address": "00:00:00:00:00:00"}),
    "protect": ("protect_reboot_camera", {"camera_id": "__confirmation_probe__"}),
    "access": ("access_unlock_door", {"door_id": "__confirmation_probe__", "duration": 2}),
    # A request-only preview: the API answers it without calling a manager, so
    # nothing reaches the NAS. The client is a documentation address.
    "drive": ("drive_remove_nfs_connection", {"client": DRIVE_SMOKE_NFS_CLIENT}),
}


def _validate_api_action_catalog(response: object) -> dict[str, Any]:
    expected_payload = json.loads(API_ACTION_CATALOG.read_text())
    expected = {item["name"] for item in expected_payload["actions"]}
    if not isinstance(response, dict) or not isinstance(response.get("items"), list):
        raise ValueError("catalog response must contain an items array")
    actual: set[str] = set()
    for index, item in enumerate(response["items"]):
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ValueError(f"catalog items[{index}].name must be a string")
        actual.add(item["name"])
    return {
        "expected_count": len(expected),
        "actual_count": len(actual),
        "missing": sorted(expected - actual),
        "unexpected": sorted(actual - expected),
        "sentinels": {product: name in actual for product, name in API_ACTION_SENTINELS.items()},
    }


def _classify_confirmation_preview_control(
    status: int,
    response: object,
    *,
    expected_tool: str,
) -> dict[str, Any]:
    tool = str(response.get("tool") or "") if isinstance(response, dict) else ""
    passed = (
        status == 200
        and isinstance(response, dict)
        and response.get("success") is True
        and response.get("requires_confirmation") is True
        and response.get("action") in {"create", "update", "delete"}
        and isinstance(response.get("preview"), dict)
        and tool == expected_tool
    )
    return {"passed": passed, "tool_returned": tool, "response": response}


def _first_listed_value(listed: object, key: str) -> str | None:
    """The first non-empty ``key`` of the items in ``listed``.

    ``listed`` is a list of items, or, for a ``"collection.field"`` key, an
    object whose ``collection`` is that list.
    """
    collection, _, field = key.rpartition(".")
    if collection:
        listed = listed.get(collection) if isinstance(listed, dict) else None
    for item in listed if isinstance(listed, list) else []:
        if isinstance(item, dict) and isinstance(item.get(field), str) and item[field]:
            return item[field]
    return None


def _selected_api_actions(
    tool_filter: list[str] | None,
) -> tuple[list[tuple[str, str, dict[str, Any]]], list[tuple[str, str, str, str]]]:
    """The sampled reads and derived reads an api-actions run calls, for a ``--tool`` filter.

    A derived read needs its seed's answer, so a run that selects it also runs
    the seed, even when the filter doesn't name the seed.
    """
    wanted = set(tool_filter or ())
    derived = [entry for entry in API_ACTION_DERIVED_READS if not wanted or entry[1] in wanted]
    seeds = {seed_tool for _product, _tool, seed_tool, _arg in derived}
    sample = [entry for entry in API_ACTIONS_SAMPLE if not wanted or entry[1] in wanted or entry[1] in seeds]
    return sample, derived


def _first_listed_id(response: object, key: str = "id") -> str | None:
    """The first ``key`` (default ``id``) in a successful action's data, or ``None``."""
    if not isinstance(response, dict) or response.get("success") is not True:
        return None
    return _first_listed_value(response.get("data"), key)


def _classify_api_action_result(success: bool | None, shape_match: bool) -> str:
    """Require current live success; historical baselines are diagnostic only."""
    return "pass" if success is True and shape_match else "regression"


def _validate_api_read_contract_probe(
    response: object,
    *,
    expected_meta: dict[str, Any],
    projected_fields: set[str] | None,
    require_non_empty: bool = False,
    expected_empty: bool = False,
    expected_item_values: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate a non-default read response without assuming live inventory."""
    errors: list[str] = []
    if not isinstance(response, dict) or response.get("success") is not True:
        return {"passed": False, "errors": ["response was not a successful action envelope"]}

    data = response.get("data")
    meta = response.get("meta")
    if not isinstance(data, list):
        errors.append("response data was not a list")
    if not isinstance(meta, dict):
        errors.append("response meta was not an object")
        meta = {}

    for key, expected in expected_meta.items():
        actual = meta.get(key)
        if actual != expected:
            errors.append(f"meta.{key} expected {expected!r}, got {actual!r}")

    limit = expected_meta.get("limit")
    if isinstance(data, list) and isinstance(limit, int) and len(data) > limit:
        errors.append(f"data length {len(data)} exceeds limit {limit}")

    if isinstance(data, list):
        if require_non_empty and not data:
            errors.append("positive control returned no rows")
        if expected_empty and data:
            errors.append(f"negative control returned {len(data)} rows")
        returned_count = meta.get("returned_count")
        if returned_count != len(data):
            errors.append(f"meta.returned_count expected {len(data)}, got {returned_count!r}")
        if "count" in meta and meta["count"] != len(data):
            errors.append(f"meta.count expected {len(data)}, got {meta['count']!r}")
        total_count = meta.get("total_count")
        if not isinstance(total_count, int) or total_count < len(data):
            errors.append(f"meta.total_count must be an integer >= {len(data)}, got {total_count!r}")

    if isinstance(data, list) and projected_fields is not None:
        for index, item in enumerate(data):
            if not isinstance(item, dict):
                errors.append(f"data[{index}] was not an object")
                continue
            unexpected = sorted(set(item) - projected_fields)
            if unexpected:
                errors.append(f"data[{index}] contains fields outside projection: {', '.join(unexpected)}")
            for key, expected in (expected_item_values or {}).items():
                if item.get(key) != expected:
                    errors.append(f"data[{index}].{key} expected {expected!r}, got {item.get(key)!r}")

    return {"passed": not errors, "errors": errors}


def _api_actions_baseline_dirs() -> dict[str, str]:
    """Map product -> baseline artifact directory under live-smoke-results/."""
    return {
        "network": "network-readonly-clean",
        "protect": "protect-readonly-clean",
        "access": "access-readonly",
        "drive": "drive-readonly",
    }


def _load_api_actions_baseline(product: str) -> dict[str, dict[str, Any]]:
    """Load the most recent MCP-direct baseline for a product.

    Returns ``{tool_name: record_dict}`` for read-only/seed records.
    Falls back to an empty mapping if no baseline directory exists.
    """
    baseline_dir = REPO_ROOT / "live-smoke-results" / _api_actions_baseline_dirs()[product]
    if not baseline_dir.is_dir():
        return {}
    candidates = sorted(baseline_dir.glob("*.json"))
    if not candidates:
        return {}
    payload = json.loads(candidates[-1].read_text())
    out: dict[str, dict[str, Any]] = {}
    for record in payload.get("records", []):
        if record.get("phase") in {"seed", "readonly"} and record.get("tool"):
            # Keep the most recent record per tool (records are appended).
            out[record["tool"]] = record
    return out


# Products registered with a console login only: skipped unless host, username
# and password are all set.
SESSION_ONLY_API_PRODUCTS = frozenset({"drive"})


def _api_actions_controllers_from_env() -> dict[str, dict[str, Any]]:
    """Build controller-registration payloads from .env, one per product.

    Returns ``{product: payload_dict}``. Missing products (e.g., no PROTECT
    creds in .env) are omitted; the phase only exercises tools for products
    actually configured.
    """
    load_dotenv(REPO_ROOT / ".env", override=True)

    def _bool(value: str | None, default: bool = False) -> bool:
        if value is None:
            return default
        return value.strip().lower() in {"1", "true", "yes", "on"}

    def _build(product: str, host_var: str, port_var: str) -> dict[str, Any] | None:
        host = os.environ.get(host_var)
        if not host:
            return None
        port = os.environ.get(port_var) or "443"
        username = os.environ.get(f"UNIFI_{product.upper()}_USERNAME") or ""
        password = os.environ.get(f"UNIFI_{product.upper()}_PASSWORD") or ""
        api_key = os.environ.get(f"UNIFI_{product.upper()}_API_KEY") or None
        if product in SESSION_ONLY_API_PRODUCTS:
            # The NAS is its own console with its own local login; the API refuses
            # a Drive controller without one and never uses an API token for it.
            if not (username and password):
                return None
            api_key = None
        verify_tls = _bool(os.environ.get(f"UNIFI_{product.upper()}_VERIFY_SSL"), False)
        scheme = "https"
        # Strip any scheme the user may have included in HOST.
        host_clean = host.replace("https://", "").replace("http://", "").rstrip("/")
        base_url = f"{scheme}://{host_clean}:{port}"
        return {
            "name": f"smoke-{product}",
            "base_url": base_url,
            "username": username,
            "password": password,
            "api_token": api_key,
            "product_kinds": [product],
            "verify_tls": verify_tls,
            "is_default": product == "network",
        }

    payloads: dict[str, dict[str, Any]] = {}
    for product, host_var, port_var in (
        ("network", "UNIFI_NETWORK_HOST", "UNIFI_NETWORK_PORT"),
        ("protect", "UNIFI_PROTECT_HOST", "UNIFI_PROTECT_PORT"),
        ("access", "UNIFI_ACCESS_HOST", "UNIFI_ACCESS_PORT"),
        ("drive", "UNIFI_DRIVE_HOST", "UNIFI_DRIVE_PORT"),
    ):
        payload = _build(product, host_var, port_var)
        if payload:
            payloads[product] = payload
    return payloads


def _register_controllers(base_url: str, headers: dict[str, str], artifact: dict[str, Any]) -> dict[str, str]:
    """Register the consoles in .env and return the controller id for each product.

    Products that share a console go on one record, with the first complete login: the server refuses a second record
    for a console it knows.
    """
    by_console: dict[str, dict[str, Any]] = {}
    for payload in _api_actions_controllers_from_env().values():
        known = by_console.setdefault(payload["base_url"], payload | {"product_kinds": []})
        known["product_kinds"] += payload["product_kinds"]
        if not (known["username"] and known["password"]):
            known |= {"username": payload["username"], "password": payload["password"]}
        known["api_token"] = known["api_token"] or payload["api_token"]
        if payload["product_kinds"] == ["access"]:
            known["access_api_token"] = payload["api_token"]
    if not by_console:
        raise RuntimeError("No controllers found in .env (expected UNIFI_{NETWORK,PROTECT,ACCESS,DRIVE}_HOST).")
    product_to_controller_id: dict[str, str] = {}
    for payload in by_console.values():
        products = payload["product_kinds"]
        status, body = _http_request("POST", f"{base_url}/v1/controllers", headers=headers, body=payload)
        if status != 201 or not isinstance(body, dict) or not body.get("id"):
            raise RuntimeError(f"failed to register {'+'.join(products)} controller: {status} {body!r}")
        for product in products:
            product_to_controller_id[product] = body["id"]
            artifact["controllers"].append(
                {"product": product, "id": body["id"], "name": body.get("name"), "base_url": body.get("base_url")}
            )
            print(f"  registered controller: {product} -> {body['id']}", flush=True)
    return product_to_controller_id


def _http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
    timeout: float = 60.0,
) -> tuple[int, dict[str, Any] | str]:
    """Tiny stdlib HTTP client. Returns (status_code, parsed_json_or_text)."""
    import urllib.error
    import urllib.request

    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, method=method, data=data)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8") or ""
            status = resp.getcode()
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8") if exc.fp else str(exc)
        status = exc.code
    if not raw:
        return status, {}
    try:
        return status, json.loads(raw)
    except json.JSONDecodeError:
        return status, raw


def _wait_for_health(base: str, deadline_s: float = 30.0) -> bool:
    end = time.time() + deadline_s
    while time.time() < end:
        try:
            status, _ = _http_request("GET", f"{base}/v1/health", timeout=2.0)
            if status == 200:
                return True
        except Exception:
            pass
        time.sleep(0.3)
    return False


def _pick_free_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _bootstrap_unifi_api(env: dict[str, str]) -> str:
    """Run `unifi-api-server migrate` and return the printed admin key plaintext."""
    completed = subprocess.run(
        ["uv", "run", "--package", "unifi-api-server", "unifi-api-server", "migrate"],
        cwd=REPO_ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    plaintext: str | None = None
    for line in completed.stdout.splitlines():
        candidate = line.strip()
        if candidate.startswith("unifi_live_") or candidate.startswith("unifi_test_"):
            plaintext = candidate
            break
    if not plaintext:
        raise RuntimeError(
            "unifi-api-server migrate did not print an admin key. stdout was:\n"
            + completed.stdout
            + "\nstderr was:\n"
            + completed.stderr
        )
    return plaintext


def _summarize_action_response(response: Any) -> dict[str, Any]:
    """Reuse summarize_payload semantics on a /v1/actions/* response."""
    if not isinstance(response, dict):
        return {}
    return summarize_payload(response)


def _baseline_count(record: dict[str, Any] | None) -> int | None:
    if not record:
        return None
    summary = record.get("summary") or {}
    for key, value in summary.items():
        if key.endswith("_count") and isinstance(value, int):
            return value
    return None


def _live_count(summary: dict[str, Any]) -> int | None:
    for key, value in summary.items():
        if key.endswith("_count") and isinstance(value, int):
            return value
    return None


def run_api_actions_phase(args: argparse.Namespace) -> int:
    """Manual-only phase: exercise read-only tools through POST /v1/actions/{name}.

    Returns 0 only when every exercised tool succeeds. Baselines provide
    comparison context, but can never convert a live API failure into a pass.
    """
    print("\n=== api-actions: spinning up unifi-api-server locally ===", flush=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="unifi-api-smoke-"))
    db_path = tmp_dir / "state.db"
    db_key = "smoke-" + datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    port = _pick_free_port()
    base_url = f"http://127.0.0.1:{port}"

    env = dict(os.environ)
    env["UNIFI_API_DB_KEY"] = db_key
    env["UNIFI_API_DB_PATH"] = str(db_path)

    started_at = datetime.now(UTC).isoformat()
    server_proc: subprocess.Popen[bytes] | None = None
    server_log = tmp_dir / "server.log"
    artifact: dict[str, Any] = {
        "phase": "api-actions",
        "started_at": started_at,
        "finished_at": None,
        "base_url": base_url,
        "db_path": str(db_path),
        "controllers": [],
        "catalog_probe": None,
        "confirmation_preview_controls": [],
        "read_contract_probes": [],
        "results": [],
        "skipped_reads": [],
        "summary": {
            "preview_controls_exercised": 0,
            "preview_controls_passed": 0,
            "read_contract_probes_exercised": 0,
            "read_contract_probes_passed": 0,
            "tools_exercised": 0,
            "passed": 0,
            "regressions": 0,
        },
    }

    try:
        print(f"  tmp db: {db_path}", flush=True)
        print(f"  http port: {port}", flush=True)
        admin_key = _bootstrap_unifi_api(env)
        print("  unifi-api-server migrate ok (admin key captured)", flush=True)

        with server_log.open("wb") as log_fh:
            server_proc = subprocess.Popen(
                [
                    "uv",
                    "run",
                    "--package",
                    "unifi-api-server",
                    "unifi-api-server",
                    "serve",
                    "--port",
                    str(port),
                ],
                cwd=REPO_ROOT,
                env=env,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
            )

        if not _wait_for_health(base_url, deadline_s=30.0):
            raise RuntimeError(f"unifi-api-server did not become healthy within 30s; see {server_log}")
        print("  unifi-api-server serve ok (/v1/health 200)", flush=True)

        auth_headers = {"Authorization": f"Bearer {admin_key}"}

        catalog_status, catalog_response = _http_request(
            "GET",
            f"{base_url}/v1/catalog/tools",
            headers=auth_headers,
        )
        try:
            catalog_probe = _validate_api_action_catalog(catalog_response)
        except (OSError, json.JSONDecodeError, ValueError, KeyError) as exc:
            catalog_probe = {
                "expected_count": None,
                "actual_count": None,
                "missing": [],
                "unexpected": [],
                "sentinels": {},
                "error": str(exc),
            }
        catalog_probe["http_status"] = catalog_status
        catalog_probe["passed"] = (
            catalog_status == 200
            and not catalog_probe.get("error")
            and not catalog_probe["missing"]
            and not catalog_probe["unexpected"]
            and all(catalog_probe["sentinels"].values())
        )
        artifact["catalog_probe"] = catalog_probe
        print(
            "  catalog probe: "
            f"passed={catalog_probe['passed']} expected={catalog_probe['expected_count']} "
            f"actual={catalog_probe['actual_count']}",
            flush=True,
        )
        if not catalog_probe["passed"]:
            artifact["summary"]["regressions"] += 1
            return 1

        # Step 1: register controllers from .env
        product_to_controller_id = _register_controllers(base_url, auth_headers, artifact)

        for product in API_CONFIRMATION_PREVIEW_CONTROLS:
            controller_id = product_to_controller_id.get(product)
            if controller_id is None:
                continue
            tool_name, tool_args = API_CONFIRMATION_PREVIEW_CONTROLS[product]
            if args.tool and tool_name not in args.tool:
                continue
            preview_status, preview_response = _http_request(
                "POST",
                f"{base_url}/v1/actions/{tool_name}",
                headers=auth_headers,
                body={
                    "site": os.environ.get("UNIFI_NETWORK_SITE") or "default",
                    "controller": controller_id,
                    "args": tool_args,
                    "confirm": False,
                },
            )
            preview_result = _classify_confirmation_preview_control(
                preview_status,
                preview_response,
                expected_tool=tool_name,
            )
            artifact["confirmation_preview_controls"].append(
                {
                    "product": product,
                    "tool": tool_name,
                    "http_status": preview_status,
                    **preview_result,
                }
            )
            print(
                f"  confirmation preview control: {tool_name} passed={preview_result['passed']}",
                flush=True,
            )
            artifact["summary"]["preview_controls_exercised"] += 1
            if preview_result["passed"]:
                artifact["summary"]["preview_controls_passed"] += 1
            else:
                artifact["summary"]["regressions"] += 1

        # Step 2: exercise the sample, comparing to baselines
        baselines = {p: _load_api_actions_baseline(p) for p in product_to_controller_id}
        site_for_product: dict[str, str] = {
            "network": os.environ.get("UNIFI_NETWORK_SITE") or "default",
            "protect": "default",
            "access": "default",
            "drive": "default",
        }
        live_action_responses: dict[str, dict[str, Any]] = {}

        def _exercise_action(product: str, tool_name: str, tool_args: dict[str, Any]) -> None:
            controller_id = product_to_controller_id[product]
            site = site_for_product[product]
            body = {
                "site": site,
                "controller": controller_id,
                "args": tool_args,
                "confirm": False,
            }
            t0 = time.perf_counter()
            try:
                status, response = _http_request(
                    "POST",
                    f"{base_url}/v1/actions/{tool_name}",
                    headers=auth_headers,
                    body=body,
                    timeout=120.0,
                )
            except Exception as exc:
                status = 0
                response = f"{type(exc).__name__}: {exc}"
            duration_ms = int((time.perf_counter() - t0) * 1000)

            success: bool | None = None
            error: str | None = None
            summary: dict[str, Any] = {}
            if status == 200 and isinstance(response, dict):
                success = response.get("success")
                if success is False:
                    error = str(response.get("error") or "")
                summary = _summarize_action_response(response)
                if success is True:
                    live_action_responses[tool_name] = response
            else:
                success = False
                error = f"HTTP {status}: {response!r}"

            baseline_record = baselines.get(product, {}).get(tool_name)
            baseline_success = baseline_record.get("success") if isinstance(baseline_record, dict) else None
            baseline_count = _baseline_count(baseline_record)
            live_count = _live_count(summary)

            shape_match = isinstance(response, dict) and ("success" in response)
            count_delta: int | None = None
            if isinstance(baseline_count, int) and isinstance(live_count, int):
                count_delta = live_count - baseline_count

            # A historical baseline is diagnostic context, not an exemption:
            # every live API action exercised in this phase must work now.
            classification = _classify_api_action_result(success, shape_match)

            artifact["results"].append(
                {
                    "product": product,
                    "tool": tool_name,
                    "controller_id": controller_id,
                    "site": site,
                    "http_status": status,
                    "success": success,
                    "error": error,
                    "duration_ms": duration_ms,
                    "shape_match": shape_match,
                    "live_count": live_count,
                    "baseline_success": baseline_success,
                    "baseline_count": baseline_count,
                    "count_delta": count_delta,
                    "classification": classification,
                    "summary": summary,
                }
            )

            artifact["summary"]["tools_exercised"] += 1
            if classification == "pass":
                artifact["summary"]["passed"] += 1
            elif classification == "regression":
                artifact["summary"]["regressions"] += 1

            print(
                f"  api-actions {classification}: {tool_name} "
                f"http={status} success={success} live_count={live_count} "
                f"baseline_count={baseline_count} ({duration_ms}ms)",
                flush=True,
            )
            if args.delay:
                time.sleep(args.delay)

        sample_reads, derived_reads = _selected_api_actions(args.tool)
        for product, tool_name, tool_args in sample_reads:
            if product not in product_to_controller_id:
                continue
            _exercise_action(product, tool_name, tool_args)

        # Reads whose argument comes from a sampled read: an id the seed listed.
        for product, tool_name, seed_tool, arg_name in derived_reads:
            if product not in product_to_controller_id:
                continue
            seed_id = _first_listed_id(
                live_action_responses.get(seed_tool), API_ACTION_DERIVED_SEED_KEYS.get(tool_name, "id")
            )
            if seed_id is None:
                artifact["skipped_reads"].append(
                    {"product": product, "tool": tool_name, "reason": f"{seed_tool} listed nothing to read"}
                )
                print(f"  api-actions skip: {tool_name} ({seed_tool} listed nothing to read)", flush=True)
                continue
            _exercise_action(product, tool_name, {arg_name: seed_id})

        # Step 3: prove representative non-default read behavior through the
        # running action endpoint. The positive control derives an exact search
        # key from the default read; the negative control proves filtering is
        # actually applied. Neither call mutates controller state.
        for product, tool_name in API_ACTION_READ_CONTRACT_PROBES:
            if product not in product_to_controller_id:
                continue
            if args.tool and tool_name not in args.tool:
                continue
            controller_id = product_to_controller_id[product]
            site = site_for_product[product]
            seed = live_action_responses.get(tool_name, {})
            seed_rows = seed.get("data") if isinstance(seed, dict) else None
            candidate = next(
                (
                    row
                    for row in seed_rows or []
                    if isinstance(row, dict) and isinstance(row.get("mac"), str) and row["mac"]
                ),
                None,
            )
            if candidate is None:
                error = "default live read returned no client with a MAC; contract probe is inconclusive"
                artifact["read_contract_probes"].append(
                    {
                        "product": product,
                        "tool": tool_name,
                        "controller_id": controller_id,
                        "site": site,
                        "control": "seed",
                        "passed": False,
                        "errors": [error],
                    }
                )
                artifact["summary"]["read_contract_probes_exercised"] += 1
                artifact["summary"]["regressions"] += 1
                print(f"  api-actions read contract: {tool_name} inconclusive ({error})", flush=True)
                continue

            mac = candidate["mac"]
            connection_type = str(candidate.get("connection_type") or "Wireless")
            filter_type = "wired" if connection_type.lower() == "wired" else "wireless"
            common_args = {
                "filter_type": filter_type,
                "include_offline": True,
                "limit": 1,
                "fields": "mac,connection_type",
            }
            controls = [
                (
                    "positive",
                    {**common_args, "search": mac},
                    {**common_args, "search": mac},
                    True,
                    False,
                    {"mac": mac, "connection_type": connection_type},
                ),
                (
                    "negative",
                    {**common_args, "search": "__unifi_live_smoke_no_match__"},
                    {**common_args, "search": "__unifi_live_smoke_no_match__"},
                    False,
                    True,
                    None,
                ),
            ]
            for control, tool_args, expected_meta, require_non_empty, expected_empty, item_values in controls:
                expected_meta.pop("include_offline")
                t0 = time.perf_counter()
                try:
                    status, response = _http_request(
                        "POST",
                        f"{base_url}/v1/actions/{tool_name}",
                        headers=auth_headers,
                        body={
                            "site": site,
                            "controller": controller_id,
                            "args": tool_args,
                            "confirm": False,
                        },
                        timeout=120.0,
                    )
                except Exception as exc:
                    status = 0
                    response = f"{type(exc).__name__}: {exc}"
                duration_ms = int((time.perf_counter() - t0) * 1000)
                validation = _validate_api_read_contract_probe(
                    response,
                    expected_meta=expected_meta,
                    projected_fields={"mac", "connection_type"},
                    require_non_empty=require_non_empty,
                    expected_empty=expected_empty,
                    expected_item_values=item_values,
                )
                passed = status == 200 and validation["passed"]
                artifact["read_contract_probes"].append(
                    {
                        "product": product,
                        "tool": tool_name,
                        "controller_id": controller_id,
                        "site": site,
                        "control": control,
                        "args": tool_args,
                        "http_status": status,
                        "passed": passed,
                        "errors": validation["errors"],
                        "duration_ms": duration_ms,
                        "summary": _summarize_action_response(response),
                    }
                )
                artifact["summary"]["read_contract_probes_exercised"] += 1
                if passed:
                    artifact["summary"]["read_contract_probes_passed"] += 1
                else:
                    artifact["summary"]["regressions"] += 1
                print(
                    f"  api-actions read contract {control}: {tool_name} "
                    f"passed={passed} http={status} ({duration_ms}ms)",
                    flush=True,
                )
                if args.delay:
                    time.sleep(args.delay)

    finally:
        artifact["finished_at"] = datetime.now(UTC).isoformat()
        if server_proc is not None and server_proc.poll() is None:
            server_proc.terminate()
            try:
                server_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server_proc.kill()
                server_proc.wait(timeout=5)

        report_dir = REPO_ROOT / args.report_dir / "phase2-api-actions"
        stamp = artifact["started_at"].replace(":", "").replace("+0000", "Z")
        path = report_dir / f"api-actions-{stamp}.json"
        write_json(path, artifact)
        print(f"\nReport: {path}", flush=True)

        # Best-effort cleanup. On regression keep the server log around for
        # diagnosis; on clean runs remove the whole tmp dir (DB key is
        # unique-per-run, so leftover files would only be clutter).
        regressed = artifact["summary"]["regressions"] > 0
        try:
            if regressed:
                kept_log = REPO_ROOT / args.report_dir / "phase2-api-actions" / f"server-log-{stamp}.txt"
                try:
                    if server_log.exists():
                        kept_log.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(server_log, kept_log)
                        print(f"Server log preserved at: {kept_log}", flush=True)
                except Exception:
                    pass
            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass

    return 1 if artifact["summary"]["regressions"] > 0 else 0


###############################################################################
# Phase: api-resources
#
# Manual-only phase. Same bootstrap as api-actions (spins up unifi-api-server locally,
# registers .env-configured controllers), then exercises the GET resource
# endpoints (clients, devices, networks, wlans, firewall rules, cameras,
# recordings, events, doors, users, credentials, visitors). For each resource that has a
# tool equivalent, also calls the matching action endpoint and compares the
# data payloads — the resource version wraps in {items, next_cursor,
# render_hint} and the action version wraps in {success: true, data,
# render_hint}; the inner item arrays should match (the action endpoint
# returns the full collection, the resource endpoint returns a paginated
# slice, so the comparison checks set-of-ids/MACs).
#
# Like api-actions, this phase is intentionally NOT wired into CI and serves
# as a Phase 3 release-readiness gate.
###############################################################################


# Sample of resource endpoints exercised through GET. Each entry is:
#   (product, path_template, query_extras, parity_tool_name_or_None,
#    parity_args_or_None, parity_collection_keys)
#
# - path_template uses {site} placeholder.
# - parity_tool_name: when set, the matching POST /v1/actions/{tool} call is
#   issued and the data shapes compared.
# - parity_collection_keys: the keys under the action's data payload that hold
#   the item collection — we look at each in order and use the first present.
API_RESOURCES_SAMPLE: list[tuple[str, str, dict[str, Any], str | None, dict[str, Any] | None, tuple[str, ...]]] = [
    (
        "network",
        "/v1/sites/{site}/clients",
        {"limit": 10},
        "unifi_list_clients",
        {"limit": 1000},
        ("clients", "items"),
    ),
    ("network", "/v1/sites/{site}/devices", {"limit": 10}, "unifi_list_devices", {}, ("devices", "items")),
    ("network", "/v1/sites/{site}/networks", {"limit": 10}, None, None, ()),
    ("network", "/v1/sites/{site}/wlans", {"limit": 10}, None, None, ()),
    ("network", "/v1/sites/{site}/firewall/rules", {"limit": 10}, None, None, ()),
    ("protect", "/v1/sites/{site}/cameras", {"limit": 10}, "protect_list_cameras", {}, ("cameras", "items")),
    ("access", "/v1/sites/{site}/doors", {"limit": 10}, "access_list_doors", {}, ("doors", "items")),
    ("access", "/v1/sites/{site}/users", {"limit": 10}, "access_list_users", {}, ("users", "items")),
    (
        "access",
        "/v1/sites/{site}/visitors",
        {"limit": 10},
        "access_list_visitors",
        {},
        ("visitors", "items"),
    ),
    # Drive: every read route. Its lists are whole (no cursor) and the action
    # data is the bare list, so the parity collection key is "data".
    ("drive", "/v1/sites/{site}/drive/system", {}, "drive_get_system_info", {}, ()),
    (
        "drive",
        "/v1/sites/{site}/drive/logs",
        {"limit": "5", "before": DRIVE_SMOKE_LOG_BEFORE},
        "drive_list_logs",
        {"limit": 5, "before": DRIVE_SMOKE_LOG_BEFORE},
        (),
    ),
    ("drive", "/v1/sites/{site}/drive/storage-pools", {}, "drive_list_storage_pools", {}, ("data",)),
    ("drive", "/v1/sites/{site}/drive/storage-usage", {}, "drive_get_storage_usage", {}, ("data",)),
    (
        "drive",
        "/v1/sites/{site}/drive/disks",
        {"include_empty": "true"},
        "drive_list_disks",
        {"include_empty": True},
        ("data",),
    ),
    ("drive", "/v1/sites/{site}/drive/network-throughput", {}, "drive_get_network_throughput", {}, ()),
    ("drive", "/v1/sites/{site}/drive/fan-profile", {}, "drive_get_fan_profile", {}, ()),
    ("drive", "/v1/sites/{site}/drive/disk-stats", {"hours": "1"}, "drive_get_disk_stats", {"hours": 1}, ()),
    ("drive", "/v1/sites/{site}/drive/shared-drives", {}, "drive_list_shared_drives", {}, ("data",)),
    (
        "drive",
        "/v1/sites/{site}/drive/shared-drives/{drive_id}",
        {},
        "drive_get_shared_drive",
        {"drive_id": "{drive_id}"},
        (),
    ),
    ("drive", "/v1/sites/{site}/drive/snapshot-overview", {}, "drive_get_snapshot_overview", {}, ()),
    (
        "drive",
        "/v1/sites/{site}/drive/snapshots/shared/{shared_drive_name}",
        {},
        "drive_list_snapshots",
        {"shared_drive_name": "{shared_drive_name}"},
        ("data",),
    ),
    ("drive", "/v1/sites/{site}/drive/file-services", {}, "drive_get_file_services", {}, ()),
    ("drive", "/v1/sites/{site}/drive/smb-advanced-settings", {}, "drive_get_smb_advanced_settings", {}, ()),
    ("drive", "/v1/sites/{site}/drive/rsync-settings", {}, "drive_get_rsync_settings", {}, ()),
    ("drive", "/v1/sites/{site}/drive/nfs-connections", {}, "drive_list_nfs_connections", {}, ("data",)),
    ("drive", "/v1/sites/{site}/drive/users", {}, "drive_list_users", {}, ("data",)),
    ("drive", "/v1/sites/{site}/drive/groups", {}, "drive_list_groups", {}, ("data",)),
]

# Response shape per resource path; anything not listed is a cursor page
# ({items, next_cursor, render_hint}). "list" is a whole list without a cursor
# ({items, render_hint}); "detail" is one object ({data, render_hint}).
API_RESOURCE_SHAPES: dict[str, str] = {
    "/v1/sites/{site}/drive/system": "detail",
    # The system log is one page: {data: {entries, next_cursor}, render_hint}.
    "/v1/sites/{site}/drive/logs": "detail",
    "/v1/sites/{site}/drive/storage-pools": "list",
    "/v1/sites/{site}/drive/storage-usage": "list",
    "/v1/sites/{site}/drive/disks": "list",
    "/v1/sites/{site}/drive/network-throughput": "detail",
    "/v1/sites/{site}/drive/fan-profile": "detail",
    "/v1/sites/{site}/drive/disk-stats": "detail",
    "/v1/sites/{site}/drive/shared-drives": "list",
    "/v1/sites/{site}/drive/shared-drives/{drive_id}": "detail",
    "/v1/sites/{site}/drive/snapshot-overview": "detail",
    "/v1/sites/{site}/drive/snapshots/shared/{shared_drive_name}": "list",
    "/v1/sites/{site}/drive/file-services": "detail",
    "/v1/sites/{site}/drive/smb-advanced-settings": "detail",
    "/v1/sites/{site}/drive/rsync-settings": "detail",
    "/v1/sites/{site}/drive/nfs-connections": "list",
    "/v1/sites/{site}/drive/users": "list",
    "/v1/sites/{site}/drive/groups": "list",
}

# Path placeholders filled from an earlier resource's items:
# placeholder -> (resource path that lists them, item key). A "collection.field"
# key reads the field of the items in a detail resource's collection: only the
# snapshot overview's shared drives are sure to be shared (the shared drive list
# also holds personal drives).
API_RESOURCE_SEEDS: dict[str, tuple[str, str]] = {
    "drive_id": ("/v1/sites/{site}/drive/shared-drives", "id"),
    "shared_drive_name": ("/v1/sites/{site}/drive/snapshot-overview", "shared_drives.shared_drive_name"),
}

# Detail resources compare these fields with the matching action's data; the
# others (uptime, load, temperatures) move between the two calls. An empty tuple
# compares only the field names: every value moves (live throughput).
API_RESOURCE_DETAIL_PARITY_FIELDS: dict[str, tuple[str, ...]] = {
    "/v1/sites/{site}/drive/system": ("mac", "model", "hostname", "firmware_version"),
    # Entries logged before today (UTC) no longer change.
    "/v1/sites/{site}/drive/logs": ("entries",),
    "/v1/sites/{site}/drive/network-throughput": (),
    "/v1/sites/{site}/drive/fan-profile": ("current_profile", "available_profiles"),
    "/v1/sites/{site}/drive/disk-stats": ("interval_seconds",),
    "/v1/sites/{site}/drive/shared-drives/{drive_id}": ("id", "name", "storage_pool_id"),
    "/v1/sites/{site}/drive/snapshot-overview": ("shared_drives",),
    "/v1/sites/{site}/drive/file-services": ("smb_enabled", "nfs_enabled", "time_machine_enabled"),
    "/v1/sites/{site}/drive/smb-advanced-settings": (
        "personal_drive_recycle_enabled",
        "personal_drive_recycle_status",
    ),
    "/v1/sites/{site}/drive/rsync-settings": ("enabled", "account_configured", "account_username", "ssh_enabled"),
}

# Network resource types intentionally expose MAC addresses as their public
# identities, while the matching action rows can also carry private controller
# ``id``/``_id`` values. Comparing the generic identifiers mixes namespaces and
# reports false parity failures even when both surfaces contain the same device.
API_RESOURCE_PARITY_ID_KEYS: dict[str, tuple[str, ...]] = {
    "/v1/sites/{site}/clients": ("mac",),
    "/v1/sites/{site}/devices": ("mac",),
    "/v1/sites/{site}/drive/storage-pools": ("id",),
    # An empty bay has no serial; it falls back to its slot number.
    "/v1/sites/{site}/drive/disks": ("serial", "slot_id"),
    "/v1/sites/{site}/drive/storage-usage": ("pool_id",),
    "/v1/sites/{site}/drive/shared-drives": ("id",),
    "/v1/sites/{site}/drive/snapshots/shared/{shared_drive_name}": ("id",),
    "/v1/sites/{site}/drive/nfs-connections": ("client",),
    "/v1/sites/{site}/drive/users": ("id",),
    "/v1/sites/{site}/drive/groups": ("id",),
}


def _resource_placeholders(path_tpl: str, site: str, seeds: dict[str, str | None]) -> tuple[dict[str, str], str | None]:
    """Values for a resource path's placeholders, or the seed path that listed nothing to fill one."""
    placeholders = {"site": site}
    for name, (seed_path, _key) in API_RESOURCE_SEEDS.items():
        if "{" + name + "}" not in path_tpl:
            continue
        value = seeds.get(name)
        if not value:
            return placeholders, seed_path
        placeholders[name] = value
    return placeholders, None


def _record_resource_seeds(path_tpl: str, items: object, seeds: dict[str, str | None]) -> None:
    """Keep the first listed value of every placeholder this resource seeds.

    ``items`` is a list resource's items, or a detail resource's data.
    """
    for name, (seed_path, key) in API_RESOURCE_SEEDS.items():
        if seed_path == path_tpl and name not in seeds:
            seeds[name] = _first_listed_value(items, key)


def _resource_shape_ok(status: int, response: object, shape: str) -> bool:
    """Whether a 200 resource body has the keys its shape promises."""
    if status != 200 or not isinstance(response, dict) or "render_hint" not in response:
        return False
    if shape == "detail":
        return isinstance(response.get("data"), dict)
    if not isinstance(response.get("items"), list):
        return False
    return shape == "list" or "next_cursor" in response


def _detail_parity(resource: object, action: object, fields: tuple[str, ...]) -> list[str]:
    """Fields whose resource and action values differ; both bodies carry the object under ``data``."""
    resource_data = resource.get("data") if isinstance(resource, dict) else None
    action_data = action.get("data") if isinstance(action, dict) else None
    if not isinstance(resource_data, dict) or not isinstance(action_data, dict):
        return list(fields) or ["data"]
    if not fields:
        # Every value moves between the two calls: both answer the same projection, so the field names match.
        return [] if set(resource_data) == set(action_data) else sorted(set(resource_data) ^ set(action_data))
    return [field for field in fields if resource_data.get(field) != action_data.get(field)]


def _items_id_set(items: Any, id_keys: tuple[str, ...] = ("id", "_id", "mac", "uuid")) -> set[str]:
    """Extract a set of stable identifiers from a list of dict items.

    Used to compare a resource-endpoint page slice to an action-endpoint full
    collection: the resource set should be a subset of the action set when
    counts agree, and the *paginated* resource slice should always be ⊆ the
    full action collection.
    """
    out: set[str] = set()
    if not isinstance(items, list):
        return out
    for entry in items:
        if not isinstance(entry, dict):
            continue
        for key in id_keys:
            value = entry.get(key)
            if value is not None and value != "":
                out.add(str(value))
                break
    return out


def _action_collection(payload: Any, candidate_keys: tuple[str, ...]) -> list[Any]:
    """Pull the collection list out of an action endpoint response.

    Handles both ``{"data": {...}}`` shapes and ``{...}`` directly. Walks the
    candidate keys in order; falls back to the first list value found at the
    top level.
    """
    if not isinstance(payload, dict):
        return []
    body = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(body, dict):
        return []
    for key in candidate_keys:
        value = body.get(key)
        if isinstance(value, list):
            return value
    # last resort: any list-of-dicts at the top level
    for value in body.values():
        if isinstance(value, list) and (not value or isinstance(value[0], dict)):
            return value
    return []


def run_api_resources_phase(args: argparse.Namespace) -> int:
    """Manual-only phase: exercise GET /v1/sites/{site}/{resource} endpoints.

    Returns 0 when every reachable resource endpoint returns 200 with a valid
    {items, next_cursor, render_hint} shape. Non-zero on a shape failure or
    HTTP 5xx. Pre-existing controller-side failures (Access UNAUTHORIZED, etc.)
    are recorded but do NOT fail the run.
    """
    print("\n=== api-resources: spinning up unifi-api-server locally ===", flush=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="unifi-api-resources-smoke-"))
    db_path = tmp_dir / "state.db"
    db_key = "smoke-" + datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    port = _pick_free_port()
    base_url = f"http://127.0.0.1:{port}"

    env = dict(os.environ)
    env["UNIFI_API_DB_KEY"] = db_key
    env["UNIFI_API_DB_PATH"] = str(db_path)

    started_at = datetime.now(UTC).isoformat()
    server_proc: subprocess.Popen[bytes] | None = None
    server_log = tmp_dir / "server.log"
    artifact: dict[str, Any] = {
        "phase": "api-resources",
        "started_at": started_at,
        "finished_at": None,
        "base_url": base_url,
        "db_path": str(db_path),
        "controllers": [],
        "results": [],
        "summary": {
            "endpoints_exercised": 0,
            "passed": 0,
            "shape_failures": 0,
            "controller_errors": 0,
            "skipped_no_controller": 0,
            "skipped_no_seed": 0,
            "parity_checked": 0,
            "parity_matches": 0,
            "parity_mismatches": 0,
        },
    }

    try:
        print(f"  tmp db: {db_path}", flush=True)
        print(f"  http port: {port}", flush=True)
        admin_key = _bootstrap_unifi_api(env)
        print("  unifi-api-server migrate ok (admin key captured)", flush=True)

        with server_log.open("wb") as log_fh:
            server_proc = subprocess.Popen(
                [
                    "uv",
                    "run",
                    "--package",
                    "unifi-api-server",
                    "unifi-api-server",
                    "serve",
                    "--port",
                    str(port),
                ],
                cwd=REPO_ROOT,
                env=env,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
            )

        if not _wait_for_health(base_url, deadline_s=30.0):
            raise RuntimeError(f"unifi-api-server did not become healthy within 30s; see {server_log}")
        print("  unifi-api-server serve ok (/v1/health 200)", flush=True)

        auth_headers = {"Authorization": f"Bearer {admin_key}"}

        # Step 1: register controllers from .env (same as api-actions).
        product_to_controller_id = _register_controllers(base_url, auth_headers, artifact)

        # Step 2: exercise resource endpoints.
        site_for_product: dict[str, str] = {
            "network": os.environ.get("UNIFI_NETWORK_SITE") or "default",
            "protect": "default",
            "access": "default",
            "drive": "default",
        }

        resource_seeds: dict[str, str | None] = {}
        for product, path_tpl, query_extras, parity_tool, parity_args, parity_keys in API_RESOURCES_SAMPLE:
            if product not in product_to_controller_id:
                artifact["summary"]["skipped_no_controller"] += 1
                print(f"  api-resources skip: {path_tpl} (no {product} controller)", flush=True)
                continue
            controller_id = product_to_controller_id[product]
            site = site_for_product[product]
            placeholders, missing_seed = _resource_placeholders(path_tpl, site, resource_seeds)
            if missing_seed is not None:
                artifact["summary"]["skipped_no_seed"] += 1
                artifact["results"].append(
                    {"product": product, "path": path_tpl, "classification": "skipped_no_seed", "seed": missing_seed}
                )
                print(f"  api-resources skip: {path_tpl} ({missing_seed} listed nothing to read)", flush=True)
                continue
            path = path_tpl.format(**placeholders)
            qs = "&".join([f"controller={controller_id}"] + [f"{k}={v}" for k, v in query_extras.items()])
            url = f"{base_url}{path}?{qs}"

            t0 = time.perf_counter()
            try:
                status, response = _http_request(
                    "GET",
                    url,
                    headers=auth_headers,
                    timeout=120.0,
                )
            except Exception as exc:
                status = 0
                response = f"{type(exc).__name__}: {exc}"
            duration_ms = int((time.perf_counter() - t0) * 1000)

            # Resource shape: a cursor page {items, next_cursor, render_hint} unless
            # API_RESOURCE_SHAPES says otherwise.
            shape = API_RESOURCE_SHAPES.get(path_tpl, "page")
            shape_match = _resource_shape_ok(status, response, shape)
            items = response.get("items") if isinstance(response, dict) else None
            if shape_match:
                _record_resource_seeds(path_tpl, response.get("data") if shape == "detail" else items, resource_seeds)
            item_count = len(items) if isinstance(items, list) else None

            classification: str
            error: str | None = None
            if shape_match:
                classification = "pass"
            elif status == 200 and isinstance(response, dict):
                classification = "shape_failure"
                error = f"missing keys / wrong types in 200 body: {sorted(response.keys())}"
            elif 500 <= (status or 0) < 600:
                classification = "shape_failure"
                error = f"HTTP {status}: {response!r}"
            elif status == 0:
                classification = "shape_failure"
                error = f"transport: {response!r}"
            else:
                # 4xx — most often controller-side: 401 from Access, 503 when
                # Protect is unreachable, etc. Recorded but not a failure.
                classification = "controller_error"
                error = f"HTTP {status}: {response!r}"

            # Parity comparison: hit the matching action endpoint and compare
            # item id sets. We treat the resource endpoint as a paginated
            # subset of the action endpoint; the resource id set should be
            # ⊆ the action id set.
            parity: dict[str, Any] | None = None
            if parity_tool and classification == "pass":
                action_body = {
                    "site": site,
                    "controller": controller_id,
                    "args": {
                        key: value.format(**placeholders) if isinstance(value, str) else value
                        for key, value in (parity_args or {}).items()
                    },
                    "confirm": False,
                }
                try:
                    a_status, a_response = _http_request(
                        "POST",
                        f"{base_url}/v1/actions/{parity_tool}",
                        headers=auth_headers,
                        body=action_body,
                        timeout=120.0,
                    )
                except Exception as exc:
                    a_status = 0
                    a_response = f"{type(exc).__name__}: {exc}"

                if (
                    a_status == 200
                    and isinstance(a_response, dict)
                    and a_response.get("success")
                    and path_tpl in API_RESOURCE_DETAIL_PARITY_FIELDS
                ):
                    differing = _detail_parity(response, a_response, API_RESOURCE_DETAIL_PARITY_FIELDS[path_tpl])
                    parity = {
                        "tool": parity_tool,
                        "action_http_status": a_status,
                        "action_success": True,
                        "compared_fields": list(API_RESOURCE_DETAIL_PARITY_FIELDS[path_tpl]),
                        "differing_fields": differing,
                        "resource_subset_of_action": not differing,
                        "resource_id_count": 1,
                        "action_id_count": 1,
                    }
                    artifact["summary"]["parity_checked"] += 1
                    if differing:
                        artifact["summary"]["parity_mismatches"] += 1
                    else:
                        artifact["summary"]["parity_matches"] += 1
                elif a_status == 200 and isinstance(a_response, dict) and a_response.get("success"):
                    action_collection = _action_collection(a_response, parity_keys)
                    parity_id_keys = API_RESOURCE_PARITY_ID_KEYS.get(
                        path_tpl,
                        ("id", "_id", "mac", "uuid"),
                    )
                    resource_ids = _items_id_set(items, parity_id_keys)
                    action_ids = _items_id_set(action_collection, parity_id_keys)
                    is_subset = resource_ids.issubset(action_ids) if resource_ids else True
                    parity = {
                        "tool": parity_tool,
                        "action_http_status": a_status,
                        "action_success": True,
                        "resource_id_count": len(resource_ids),
                        "action_id_count": len(action_ids),
                        "resource_subset_of_action": is_subset,
                    }
                    artifact["summary"]["parity_checked"] += 1
                    if is_subset:
                        artifact["summary"]["parity_matches"] += 1
                    else:
                        artifact["summary"]["parity_mismatches"] += 1
                else:
                    parity = {
                        "tool": parity_tool,
                        "action_http_status": a_status,
                        "action_success": (a_response.get("success") if isinstance(a_response, dict) else None),
                        "note": "action endpoint failed; parity skipped",
                    }

            artifact["results"].append(
                {
                    "product": product,
                    "path": path,
                    "controller_id": controller_id,
                    "site": site,
                    "http_status": status,
                    "shape_match": shape_match,
                    "item_count": item_count,
                    "next_cursor_present": (bool(response.get("next_cursor")) if isinstance(response, dict) else False),
                    "render_hint_present": (
                        response.get("render_hint") is not None if isinstance(response, dict) else False
                    ),
                    "duration_ms": duration_ms,
                    "classification": classification,
                    "error": error,
                    "parity": parity,
                }
            )

            artifact["summary"]["endpoints_exercised"] += 1
            if classification == "pass":
                artifact["summary"]["passed"] += 1
            elif classification == "shape_failure":
                artifact["summary"]["shape_failures"] += 1
            elif classification == "controller_error":
                artifact["summary"]["controller_errors"] += 1

            parity_note = ""
            if parity:
                if "resource_subset_of_action" in parity:
                    parity_note = (
                        f" parity={'ok' if parity['resource_subset_of_action'] else 'MISMATCH'}"
                        f" (r={parity['resource_id_count']} a={parity['action_id_count']})"
                    )
                else:
                    parity_note = " parity=skip"
            print(
                f"  api-resources {classification}: {path} "
                f"http={status} items={item_count} ({duration_ms}ms){parity_note}",
                flush=True,
            )
            if args.delay:
                time.sleep(args.delay)

    finally:
        artifact["finished_at"] = datetime.now(UTC).isoformat()
        if server_proc is not None and server_proc.poll() is None:
            server_proc.terminate()
            try:
                server_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server_proc.kill()
                server_proc.wait(timeout=5)

        report_dir = REPO_ROOT / args.report_dir / "phase3-api-resources"
        stamp = artifact["started_at"].replace(":", "").replace("+0000", "Z")
        path = report_dir / f"api-resources-{stamp}.json"
        write_json(path, artifact)
        print(f"\nReport: {path}", flush=True)

        # On failure preserve the server log; otherwise tear down the tmp dir.
        failed = artifact["summary"]["shape_failures"] > 0 or artifact["summary"]["parity_mismatches"] > 0
        try:
            if failed:
                kept_log = REPO_ROOT / args.report_dir / "phase3-api-resources" / f"server-log-{stamp}.txt"
                try:
                    if server_log.exists():
                        kept_log.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(server_log, kept_log)
                        print(f"Server log preserved at: {kept_log}", flush=True)
                except Exception:
                    pass
            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass

    if artifact["summary"]["shape_failures"] > 0:
        return 1
    if artifact["summary"]["parity_mismatches"] > 0:
        return 1
    return 0


###############################################################################
# Phase 4B: --phase api-streams
# ---------------------------------------------------------------------------
# Manual-only phase. Same bootstrap as api-actions / api-resources (spins up
# unifi-api-server locally, registers the .env-configured controllers), then opens an
# SSE client to ``GET /v1/streams/{product}/events?controller={cid}`` for each
# (controller × product) pair and reads frames for ~35s. Pass criterion: ≥1
# event OR ≥1 keepalive frame received within the window (the server emits a
# ``: keepalive`` comment every 30s, so even an idle controller will pass on
# the first keepalive boundary).
#
# Like api-actions / api-resources, this phase is intentionally NOT wired into
# CI and serves as the Phase 4B release-readiness gate.
###############################################################################


# Products whose stream endpoint we exercise. One row per product; the harness
# only opens the stream for products that have a registered controller from
# .env.
API_STREAMS_PRODUCTS: tuple[str, ...] = ("network", "protect", "access")


def _read_sse_window(
    base_url: str,
    path: str,
    headers: dict[str, str],
    *,
    duration_s: float,
) -> dict[str, Any]:
    """Open an SSE GET, read frames for ~duration_s, classify the result.

    Uses stdlib urllib for a streaming read. Frames are SSE blocks separated
    by a blank line (``\\n\\n``); ``: keepalive`` comments and ``event:`` /
    ``data:`` event blocks are both counted. ``select`` is used to wait for
    socket readability with a short timeout so we can re-check the wall-clock
    deadline without poisoning the underlying HTTPResponse with a socket
    timeout (which makes subsequent reads raise "cannot read from timed out
    object").
    """
    import select
    import urllib.error
    import urllib.request

    url = f"{base_url}{path}"
    req = urllib.request.Request(url, method="GET")
    req.add_header("Accept", "text/event-stream")
    for k, v in headers.items():
        req.add_header(k, v)

    events = 0
    keepalives = 0
    first_frame_at: float | None = None
    started = time.perf_counter()
    deadline = started + duration_s

    try:
        resp = urllib.request.urlopen(req, timeout=10.0)
    except urllib.error.HTTPError as exc:
        body = b""
        try:
            if exc.fp:
                body = exc.fp.read()
        except Exception:
            pass
        return {
            "endpoint": path,
            "status": "controller_error",
            "http": exc.code,
            "body": body[:500].decode("utf-8", "replace"),
            "events": 0,
            "keepalives": 0,
            "first_frame_ms": None,
        }
    except Exception as exc:
        return {
            "endpoint": path,
            "status": "shape_failure",
            "error": f"{type(exc).__name__}: {exc}"[:200],
            "events": 0,
            "keepalives": 0,
            "first_frame_ms": None,
        }

    try:
        if resp.status != 200:
            try:
                body = resp.read()
            except Exception:
                body = b""
            return {
                "endpoint": path,
                "status": "controller_error",
                "http": resp.status,
                "body": body[:500].decode("utf-8", "replace"),
                "events": 0,
                "keepalives": 0,
                "first_frame_ms": None,
            }

        # Reach down to the underlying file object so we can select() on its
        # fileno. urllib's HTTPResponse exposes .fp (a socket file-like).
        fp = getattr(resp, "fp", None)
        try:
            fileno = fp.fileno() if fp is not None else resp.fileno()
        except Exception:
            fileno = None

        buf = b""
        while time.perf_counter() < deadline:
            remaining = deadline - time.perf_counter()
            if fileno is not None:
                try:
                    rlist, _, _ = select.select([fileno], [], [], min(1.0, remaining))
                except (ValueError, OSError):
                    # File descriptor closed underneath us.
                    break
                if not rlist:
                    continue
            try:
                # read1 returns whatever bytes are buffered without waiting
                # for more — exactly what we want for SSE.
                chunk = resp.read1(4096) if hasattr(resp, "read1") else resp.read(4096)
            except Exception as exc:
                if events + keepalives == 0:
                    return {
                        "endpoint": path,
                        "status": "shape_failure",
                        "error": f"{type(exc).__name__}: {exc}"[:200],
                        "events": events,
                        "keepalives": keepalives,
                        "first_frame_ms": None,
                    }
                break
            if not chunk:
                # Server closed the connection.
                break
            if first_frame_at is None:
                first_frame_at = time.perf_counter()
            buf += chunk
            while b"\n\n" in buf:
                frame, _, buf = buf.partition(b"\n\n")
                if not frame:
                    continue
                if frame.startswith(b": keepalive"):
                    keepalives += 1
                elif b"event:" in frame and b"data:" in frame:
                    events += 1
    finally:
        try:
            resp.close()
        except Exception:
            pass

    passed = (events + keepalives) > 0
    first_frame_ms = int((first_frame_at - started) * 1000) if first_frame_at is not None else None
    return {
        "endpoint": path,
        "status": "pass" if passed else "shape_failure",
        "events": events,
        "keepalives": keepalives,
        "first_frame_ms": first_frame_ms,
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }


def run_api_streams_phase(args: argparse.Namespace) -> int:
    """Manual-only phase: exercise GET /v1/streams/{product}/events SSE.

    Returns 0 when every reachable stream endpoint receives ≥1 event or
    ≥1 keepalive within the read window. Non-zero on a shape failure (no
    frames received; HTTP 5xx; transport error). Pre-existing controller-side
    failures (HTTP 4xx that are not 401/403) are recorded as ``controller_error``
    but do NOT fail the run.
    """
    print("\n=== api-streams: spinning up unifi-api-server locally ===", flush=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="unifi-api-streams-smoke-"))
    db_path = tmp_dir / "state.db"
    db_key = "smoke-" + datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    port = _pick_free_port()
    base_url = f"http://127.0.0.1:{port}"

    # Per-stream read window. 35s ensures we cross the 30s server keepalive
    # boundary at least once for an idle controller; busy controllers will
    # almost always emit a real event well before that.
    window_s = 35.0

    env = dict(os.environ)
    env["UNIFI_API_DB_KEY"] = db_key
    env["UNIFI_API_DB_PATH"] = str(db_path)

    started_at = datetime.now(UTC).isoformat()
    server_proc: subprocess.Popen[bytes] | None = None
    server_log = tmp_dir / "server.log"
    artifact: dict[str, Any] = {
        "phase": "api-streams",
        "started_at": started_at,
        "finished_at": None,
        "base_url": base_url,
        "db_path": str(db_path),
        "window_s": window_s,
        "controllers": [],
        "results": [],
        "summary": {
            "endpoints_exercised": 0,
            "passed": 0,
            "shape_failures": 0,
            "controller_errors": 0,
            "skipped_no_controller": 0,
        },
    }

    try:
        print(f"  tmp db: {db_path}", flush=True)
        print(f"  http port: {port}", flush=True)
        admin_key = _bootstrap_unifi_api(env)
        print("  unifi-api-server migrate ok (admin key captured)", flush=True)

        with server_log.open("wb") as log_fh:
            server_proc = subprocess.Popen(
                [
                    "uv",
                    "run",
                    "--package",
                    "unifi-api-server",
                    "unifi-api-server",
                    "serve",
                    "--port",
                    str(port),
                ],
                cwd=REPO_ROOT,
                env=env,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
            )

        if not _wait_for_health(base_url, deadline_s=30.0):
            raise RuntimeError(f"unifi-api-server did not become healthy within 30s; see {server_log}")
        print("  unifi-api-server serve ok (/v1/health 200)", flush=True)

        auth_headers = {"Authorization": f"Bearer {admin_key}"}

        # Step 1: register controllers from .env (same as api-actions/resources).
        product_to_controller_id = _register_controllers(base_url, auth_headers, artifact)

        # Step 2: exercise each (registered controller × matching product) SSE.
        for product in API_STREAMS_PRODUCTS:
            if product not in product_to_controller_id:
                artifact["summary"]["skipped_no_controller"] += 1
                artifact["results"].append(
                    {
                        "product": product,
                        "endpoint": f"/v1/streams/{product}/events",
                        "controller_id": None,
                        "classification": "skipped_no_controller",
                        "events": 0,
                        "keepalives": 0,
                        "first_frame_ms": None,
                        "error": f"no {product} controller registered from .env",
                    }
                )
                print(f"  api-streams skip: /v1/streams/{product}/events (no {product} controller)", flush=True)
                continue

            controller_id = product_to_controller_id[product]
            path = f"/v1/streams/{product}/events?controller={controller_id}"

            print(f"  api-streams open: {path} (window={window_s:.0f}s)...", flush=True)
            outcome = _read_sse_window(
                base_url,
                path,
                auth_headers,
                duration_s=window_s,
            )
            classification = outcome.get("status", "shape_failure")

            artifact["results"].append(
                {
                    "product": product,
                    "endpoint": outcome.get("endpoint", path),
                    "controller_id": controller_id,
                    "classification": classification,
                    "events": outcome.get("events", 0),
                    "keepalives": outcome.get("keepalives", 0),
                    "first_frame_ms": outcome.get("first_frame_ms"),
                    "duration_ms": outcome.get("duration_ms"),
                    "http": outcome.get("http"),
                    "body": outcome.get("body"),
                    "error": outcome.get("error"),
                }
            )

            artifact["summary"]["endpoints_exercised"] += 1
            if classification == "pass":
                artifact["summary"]["passed"] += 1
            elif classification == "controller_error":
                artifact["summary"]["controller_errors"] += 1
            else:
                artifact["summary"]["shape_failures"] += 1

            print(
                f"  api-streams {classification}: /v1/streams/{product}/events "
                f"events={outcome.get('events', 0)} "
                f"keepalives={outcome.get('keepalives', 0)} "
                f"first_frame_ms={outcome.get('first_frame_ms')}",
                flush=True,
            )
            if args.delay:
                time.sleep(args.delay)

    finally:
        artifact["finished_at"] = datetime.now(UTC).isoformat()
        if server_proc is not None and server_proc.poll() is None:
            server_proc.terminate()
            try:
                server_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server_proc.kill()
                server_proc.wait(timeout=5)

        report_dir = REPO_ROOT / args.report_dir / "phase4b-api-streams"
        stamp = artifact["started_at"].replace(":", "").replace("+0000", "Z")
        out_path = report_dir / f"api-streams-{stamp}.json"
        write_json(out_path, artifact)
        print(f"\nReport: {out_path}", flush=True)

        # On failure preserve the server log; otherwise tear down the tmp dir.
        failed = artifact["summary"]["shape_failures"] > 0
        try:
            if failed:
                kept_log = REPO_ROOT / args.report_dir / "phase4b-api-streams" / f"server-log-{stamp}.txt"
                try:
                    if server_log.exists():
                        kept_log.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(server_log, kept_log)
                        print(f"Server log preserved at: {kept_log}", flush=True)
                except Exception:
                    pass
            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass

    if artifact["summary"]["shape_failures"] > 0:
        return 1
    return 0


def main() -> int:
    args = parse_args()
    if args.phase == "support" and args.server not in (*SUPPORT_BUNDLE_SERVERS, "all"):
        # No support-bundle service exists for this server; never fabricate one.
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        reason = (
            f"{args.server} has no support-bundle tool; the support phase covers {', '.join(SUPPORT_BUNDLE_SERVERS)}"
        )
        write_json(
            REPO_ROOT / args.report_dir / f"support-{stamp}.json",
            {"server": args.server, "phase": "support", "status": "unsupported", "success": None, "reason": reason},
        )
        print(f"{args.server} support unsupported: {reason}", flush=True)
        return 2
    if args.phase == "support":
        from support_smoke import run_support_phase

        report = asyncio.run(run_support_phase(args.server, REPO_ROOT, args.support_plugin_root))
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        write_json(REPO_ROOT / args.report_dir / f"support-{stamp}.json", report)
        return 0 if report["success"] else 1
    if args.phase == "api-actions":
        return run_api_actions_phase(args)
    if args.phase == "api-resources":
        return run_api_resources_phase(args)
    if args.phase == "api-streams":
        return run_api_streams_phase(args)
    if args.server == "all":
        return run_all_servers(args)
    return asyncio.run(run_one(args))


if __name__ == "__main__":
    raise SystemExit(main())
