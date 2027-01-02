#!/usr/bin/env python3
"""Smoke test MCP standard surfaces over the real stdio transport.

This validates both current Discover negotiation and the legacy Initialize
handshake without invoking controller operations: ``tools/list`` plus the
read-only tool-index and lazy-loader meta-tools across the supported
registration modes.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import LATEST_PROTOCOL_VERSION
from unifi_mcp_shared.metadata import PROJECT_WEBSITE_URL
from unifi_mcp_shared.protocol import DEFAULT_MCP_PROTOCOL_REVISION

REPO_ROOT = Path(__file__).resolve().parent.parent
REGISTRATION_MODES = ("lazy", "eager", "meta_only")
CLIENT_MODES = ("auto", "legacy")


class MetadataSmokeError(AssertionError):
    """Raised when MCP metadata does not match the expected contract."""


@dataclass(frozen=True)
class ServerSpec:
    package: str
    command: str
    expected_name: str
    prefix: str
    index_tool: str
    expected_index_title: str
    representative_tool: str
    # Whether lazy mode lists the representative tool directly at startup.
    representative_direct: bool = False
    # A server whose tools all read offers no dispatcher for changes.
    reads_only: bool = False

    @property
    def dispatchers(self) -> set[str]:
        return {
            f"{self.prefix}_{effect}" for effect in (("read",) if self.reads_only else ("read", "change", "disrupt"))
        }


SERVER_SPECS = {
    "network": ServerSpec(
        package="unifi-network-mcp",
        command="unifi-network-mcp",
        expected_name="unifi-network-mcp",
        prefix="unifi",
        index_tool="unifi_tool_index",
        expected_index_title="UniFi Network Tool Index",
        representative_tool="unifi_list_clients",
    ),
    "protect": ServerSpec(
        package="unifi-protect-mcp",
        command="unifi-protect-mcp",
        expected_name="unifi-protect-mcp",
        prefix="protect",
        index_tool="protect_tool_index",
        expected_index_title="UniFi Protect Tool Index",
        representative_tool="protect_list_cameras",
    ),
    "access": ServerSpec(
        package="unifi-access-mcp",
        command="unifi-access-mcp",
        expected_name="unifi-access-mcp",
        prefix="access",
        index_tool="access_tool_index",
        expected_index_title="UniFi Access Tool Index",
        representative_tool="access_list_doors",
    ),
    "sitemanager": ServerSpec(
        package="unifi-sitemanager-mcp",
        command="unifi-sitemanager-mcp",
        expected_name="unifi-sitemanager-mcp",
        prefix="sitemanager",
        index_tool="sitemanager_tool_index",
        expected_index_title="UniFi Site Manager Tool Index",
        representative_tool="sitemanager_list_hosts",
        representative_direct=True,
        reads_only=True,
    ),
    "innerspace": ServerSpec(
        package="unifi-innerspace-mcp",
        command="unifi-innerspace-mcp",
        expected_name="unifi-innerspace-mcp",
        prefix="innerspace",
        index_tool="innerspace_tool_index",
        expected_index_title="UniFi InnerSpace Tool Index",
        representative_tool="innerspace_list_floor_plans",
        representative_direct=True,
    ),
    "drive": ServerSpec(
        package="unifi-drive-mcp",
        command="unifi-drive-mcp",
        expected_name="unifi-drive-mcp",
        prefix="drive",
        index_tool="drive_tool_index",
        expected_index_title="UniFi Drive Tool Index",
        representative_tool="drive_list_disks",
    ),
}

EXPECTED_ICON_SIZES = [["48x48"], ["96x96"], ["192x192"]]
OFFLINE_SERVER_NAMES = ("network", "protect", "access", "sitemanager", "innerspace", "drive")


def _field(obj: Any, name: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(name)
    value = getattr(obj, name, None)
    if value is not None:
        return value
    if hasattr(obj, "model_dump"):
        return obj.model_dump(by_alias=True).get(name)
    return None


def _tool_by_name(tools: list[Any]) -> dict[str, Any]:
    return {_field(tool, "name"): tool for tool in tools}


def validate_icons(icons: list[Any] | None, *, label: str) -> None:
    """Validate that MCP icons are PNG data URIs at the expected sizes."""
    if icons is None:
        raise MetadataSmokeError(f"{label}: missing icons")
    if len(icons) != 3:
        raise MetadataSmokeError(f"{label}: expected 3 icons, got {len(icons)}")

    sizes = [_field(icon, "sizes") for icon in icons]
    if sizes != EXPECTED_ICON_SIZES:
        raise MetadataSmokeError(f"{label}: expected icon sizes {EXPECTED_ICON_SIZES}, got {sizes}")

    mime_types = {_field(icon, "mimeType") for icon in icons}
    if mime_types != {"image/png"}:
        raise MetadataSmokeError(f"{label}: expected image/png icons, got {sorted(mime_types)}")

    prefix = "data:image/png;base64,"
    for icon in icons:
        src = _field(icon, "src")
        if not isinstance(src, str) or not src.startswith(prefix):
            raise MetadataSmokeError(f"{label}: icon src is not a PNG data URI")
        data = base64.b64decode(src.removeprefix(prefix))
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            raise MetadataSmokeError(f"{label}: icon src is not PNG data")


def validate_connection(spec: ServerSpec, client: Client, *, client_mode: str) -> None:
    """Validate negotiated protocol and server metadata for either handshake."""
    expected_protocol = LATEST_PROTOCOL_VERSION if client_mode == "auto" else DEFAULT_MCP_PROTOCOL_REVISION
    protocol_version = client.protocol_version
    if protocol_version != expected_protocol:
        raise MetadataSmokeError(
            f"{spec.expected_name}: expected protocolVersion {expected_protocol!r}, got {protocol_version!r}"
        )

    capabilities = client.server_capabilities
    tools_capability = _field(capabilities, "tools")
    if tools_capability is None:
        raise MetadataSmokeError(f"{spec.expected_name}: server did not advertise tools capability")

    validate_server_metadata(spec, client.server_info)


def validate_server_metadata(spec: ServerSpec, server_info: Any) -> None:
    """Validate initialize.serverInfo metadata."""
    name = _field(server_info, "name")
    if name != spec.expected_name:
        raise MetadataSmokeError(f"{spec.expected_name}: expected server name {spec.expected_name!r}, got {name!r}")

    website_url = _field(server_info, "websiteUrl")
    if website_url != PROJECT_WEBSITE_URL:
        raise MetadataSmokeError(
            f"{spec.expected_name}: expected websiteUrl {PROJECT_WEBSITE_URL!r}, got {website_url!r}"
        )

    version = _field(server_info, "version")
    if not version:
        raise MetadataSmokeError(f"{spec.expected_name}: missing server version")

    validate_icons(_field(server_info, "icons"), label=spec.expected_name)


def validate_tool_schema(tool: Any, *, label: str) -> None:
    """Validate standard MCP Tool fields that must always be present."""
    input_schema = _field(tool, "inputSchema")
    if not isinstance(input_schema, dict):
        raise MetadataSmokeError(f"{label}: missing inputSchema")
    if input_schema.get("type") != "object":
        raise MetadataSmokeError(f"{label}: expected object inputSchema, got {input_schema!r}")

    description = _field(tool, "description")
    if not description:
        raise MetadataSmokeError(f"{label}: missing description")


def validate_meta_tool_surface(spec: ServerSpec, tools: list[Any]) -> None:
    """Validate tools/list includes the expected lazy-loading meta-tools."""
    by_name = _tool_by_name(tools)
    tool = by_name.get(spec.index_tool)
    if tool is None:
        raise MetadataSmokeError(f"{spec.expected_name}: missing {spec.index_tool} in tools/list")

    title = _field(tool, "title")
    if title != spec.expected_index_title:
        raise MetadataSmokeError(
            f"{spec.expected_name}: {spec.index_tool} expected title {spec.expected_index_title!r}, got {title!r}"
        )

    validate_tool_schema(tool, label=f"{spec.expected_name}:{spec.index_tool}")
    annotations = _field(tool, "annotations")
    if _field(annotations, "readOnlyHint") is not True or _field(annotations, "openWorldHint") is not False:
        raise MetadataSmokeError(f"{spec.expected_name}: {spec.index_tool} missing read-only closed-world annotations")

    required_meta_tools = {spec.index_tool, *spec.dispatchers}
    missing = sorted(required_meta_tools - set(by_name))
    if missing:
        raise MetadataSmokeError(f"{spec.expected_name}: missing meta-tools in tools/list: {missing}")


def validate_mode_tools(spec: ServerSpec, tools: list[Any], *, registration_mode: str) -> None:
    """Validate registration-mode-specific standard tools/list behavior."""
    by_name = _tool_by_name(tools)
    load_tool_name = f"{spec.prefix}_load_tools"
    representative = by_name.get(spec.representative_tool)
    load_tool = by_name.get(load_tool_name)

    if registration_mode == "lazy":
        if load_tool is None:
            raise MetadataSmokeError(f"{spec.expected_name}: lazy mode missing {load_tool_name}")
        validate_tool_schema(load_tool, label=f"{spec.expected_name}:{load_tool_name}")
        annotations = _field(load_tool, "annotations")
        if _field(annotations, "idempotentHint") is not True or _field(annotations, "openWorldHint") is not False:
            raise MetadataSmokeError(
                f"{spec.expected_name}: {load_tool_name} missing idempotent closed-world annotations"
            )
        if "notifications/tools/list_changed" not in (_field(load_tool, "description") or ""):
            raise MetadataSmokeError(f"{spec.expected_name}: {load_tool_name} does not document list_changed refresh")
        if spec.representative_direct:
            if representative is None:
                raise MetadataSmokeError(
                    f"{spec.expected_name}: lazy mode should list {spec.representative_tool} directly"
                )
            if _field(_field(representative, "annotations"), "readOnlyHint") is not True:
                raise MetadataSmokeError(
                    f"{spec.expected_name}: directly listed {spec.representative_tool} is not read-only"
                )
        elif representative is not None:
            raise MetadataSmokeError(
                f"{spec.expected_name}: lazy mode should not expose {spec.representative_tool} before loading"
            )
        return

    if registration_mode == "meta_only":
        if load_tool is not None:
            raise MetadataSmokeError(f"{spec.expected_name}: meta_only mode should not expose {load_tool_name}")
        if representative is not None:
            raise MetadataSmokeError(
                f"{spec.expected_name}: meta_only mode should not expose {spec.representative_tool} directly"
            )
        return

    if registration_mode == "eager":
        if load_tool is not None:
            raise MetadataSmokeError(f"{spec.expected_name}: eager mode should not expose {load_tool_name}")
        if representative is None:
            raise MetadataSmokeError(f"{spec.expected_name}: eager mode missing {spec.representative_tool}")
        validate_tool_schema(representative, label=f"{spec.expected_name}:{spec.representative_tool}")
        annotations = _field(representative, "annotations")
        if _field(annotations, "openWorldHint") is not False:
            raise MetadataSmokeError(
                f"{spec.expected_name}: {spec.representative_tool} missing closed-world annotation"
            )
        output_schema = _field(representative, "outputSchema")
        if not isinstance(output_schema, dict):
            raise MetadataSmokeError(f"{spec.expected_name}: {spec.representative_tool} missing outputSchema")
        if not {"success", "data", "error"}.issubset(output_schema.get("properties", {})):
            raise MetadataSmokeError(
                f"{spec.expected_name}: {spec.representative_tool} outputSchema does not describe UniFi response"
            )
        return

    raise MetadataSmokeError(f"Unknown registration mode: {registration_mode}")


def parse_meta_tool_result(result: Any, *, label: str) -> dict[str, Any]:
    """Decode the JSON object returned by a metadata meta-tool."""
    if _field(result, "isError"):
        raise MetadataSmokeError(f"{label}: meta-tool returned an error")
    for block in _field(result, "content") or []:
        if _field(block, "type") == "text":
            try:
                payload = json.loads(_field(block, "text"))
            except (TypeError, json.JSONDecodeError) as exc:
                raise MetadataSmokeError(f"{label}: invalid JSON response") from exc
            if isinstance(payload, dict):
                return payload
    raise MetadataSmokeError(f"{label}: missing JSON text response")


def validate_index_catalog(spec: ServerSpec, payload: dict[str, Any], *, registration_mode: str) -> None:
    """Validate real tool-index membership, schemas, and annotations."""
    indexed_tools = payload.get("tools")
    if not isinstance(indexed_tools, list) or payload.get("count") != len(indexed_tools):
        raise MetadataSmokeError(f"{spec.expected_name}: malformed {spec.index_tool} catalog")

    by_name = _tool_by_name(indexed_tools)
    representative = by_name.get(spec.representative_tool)
    if registration_mode == "meta_only":
        if representative is not None:
            raise MetadataSmokeError(
                f"{spec.expected_name}: meta_only index unexpectedly contains {spec.representative_tool}"
            )
        required_meta_tools = {spec.index_tool, *spec.dispatchers}
        missing = sorted(required_meta_tools - set(by_name))
        if missing:
            raise MetadataSmokeError(f"{spec.expected_name}: meta_only index missing meta-tools: {missing}")
        return

    if representative is None:
        raise MetadataSmokeError(f"{spec.expected_name}: {registration_mode} index missing {spec.representative_tool}")
    schema = _field(representative, "schema")
    if not isinstance(schema, dict) or not isinstance(schema.get("input"), dict):
        raise MetadataSmokeError(f"{spec.expected_name}: indexed {spec.representative_tool} missing input schema")
    annotations = _field(representative, "annotations")
    if _field(annotations, "openWorldHint") is not False:
        raise MetadataSmokeError(
            f"{spec.expected_name}: indexed {spec.representative_tool} missing closed-world annotation"
        )


def smoke_env(*, registration_mode: str, use_current_env: bool = False) -> dict[str, str]:
    """Build the environment used by the metadata smoke server subprocesses."""
    env = os.environ.copy()
    if not use_current_env:
        # Drop every inherited controller setting, including _FILE/_COMMAND
        # indirections and ports, so offline servers only see the dummies below.
        env = {name: value for name, value in env.items() if not name.startswith("UNIFI_")}
        env.update(
            {
                "UNIFI_HOST": "127.0.0.1",
                "UNIFI_USERNAME": "metadata-smoke",
                "UNIFI_PASSWORD": "metadata-smoke",
                "UNIFI_API_KEY": "metadata-smoke",
                "UNIFI_ACCESS_API_KEY": "metadata-smoke",
                "UNIFI_NETWORK_HOST": "127.0.0.1",
                "UNIFI_NETWORK_USERNAME": "metadata-smoke",
                "UNIFI_NETWORK_PASSWORD": "metadata-smoke",
                "UNIFI_NETWORK_API_KEY": "metadata-smoke",
                "UNIFI_PROTECT_HOST": "127.0.0.1",
                "UNIFI_PROTECT_USERNAME": "metadata-smoke",
                "UNIFI_PROTECT_PASSWORD": "metadata-smoke",
                "UNIFI_PROTECT_API_KEY": "metadata-smoke",
                "UNIFI_ACCESS_HOST": "127.0.0.1",
                "UNIFI_ACCESS_USERNAME": "metadata-smoke",
                "UNIFI_ACCESS_PASSWORD": "metadata-smoke",
                "UNIFI_DRIVE_HOST": "127.0.0.1",
                "UNIFI_DRIVE_USERNAME": "metadata-smoke",
                "UNIFI_DRIVE_PASSWORD": "metadata-smoke",
            }
        )
    # Site Manager serves setup mode without its key. The smoke lists tools and
    # reads the index; it calls no Site Manager tool, so the dummy is never sent.
    # A key the operator supplies in any spelling is left alone, and so is a
    # settings file, which may name one: two sources at once are refused at startup.
    spellings = ("UNIFI_SITEMANAGER_API_KEY", "UNIFI_SITEMANAGER_API_KEY_FILE", "UNIFI_SITEMANAGER_API_KEY_COMMAND")
    if not any(env.get(name) for name in (*spellings, "UNIFI_SETTINGS_FILE")):
        env["UNIFI_SITEMANAGER_API_KEY"] = "metadata-smoke"
    env["UNIFI_MCP_HTTP_ENABLED"] = "false"
    env["UNIFI_TOOL_REGISTRATION_MODE"] = registration_mode
    return env


def selected_server_names(*, server: str, use_current_env: bool) -> list[str]:
    """Return the servers that can be smoke-tested for this invocation."""
    if server != "all":
        return [server]

    if use_current_env:
        return list(SERVER_SPECS)
    return list(OFFLINE_SERVER_NAMES)


async def smoke_server(
    spec: ServerSpec,
    *,
    registration_mode: str,
    client_mode: str,
    use_current_env: bool = False,
) -> str:
    """Run the stdio MCP smoke for one server and return a one-line summary."""
    env = smoke_env(registration_mode=registration_mode, use_current_env=use_current_env)

    params = StdioServerParameters(
        command="uv",
        args=["run", "--no-sync", "--package", spec.package, spec.command],
        cwd=REPO_ROOT,
        env=env,
    )

    async with Client(params, mode=client_mode) as client:
        validate_connection(spec, client, client_mode=client_mode)

        tools_result = await client.list_tools()
        validate_meta_tool_surface(spec, tools_result.tools)
        validate_mode_tools(spec, tools_result.tools, registration_mode=registration_mode)

        if not spec.reads_only:
            # Before the index is read: a server has to know what kind of tool it is asked for from its first call.
            refused = parse_meta_tool_result(
                await client.call_tool(f"{spec.prefix}_change", {"tool": spec.representative_tool}),
                label=f"{spec.expected_name}:{spec.prefix}_change",
            )
            if refused.get("run_with") != f"{spec.prefix}_read":
                raise MetadataSmokeError(
                    f"{spec.expected_name}: {spec.prefix}_change did not refuse {spec.representative_tool}: {refused}"
                )

        index_result = await client.call_tool(spec.index_tool, {"include_schemas": True})
        index_payload = parse_meta_tool_result(
            index_result,
            label=f"{spec.expected_name}:{spec.index_tool}",
        )
        validate_index_catalog(spec, index_payload, registration_mode=registration_mode)

        if registration_mode == "lazy":
            load_tool_name = f"{spec.prefix}_load_tools"
            load_result = await client.call_tool(load_tool_name, {"tools": [spec.representative_tool]})
            if _field(load_result, "isError"):
                raise MetadataSmokeError(
                    f"{spec.expected_name}: failed to warm lazy catalog with {spec.representative_tool}"
                )
            warmed_tools = await client.list_tools(cache_mode="refresh")
            warmed_by_name = _tool_by_name(warmed_tools.tools)
            representative = warmed_by_name.get(spec.representative_tool)
            if representative is None:
                raise MetadataSmokeError(
                    f"{spec.expected_name}: warmed lazy tools/list missing {spec.representative_tool}"
                )
            annotations = _field(representative, "annotations")
            if _field(annotations, "openWorldHint") is not False:
                raise MetadataSmokeError(
                    f"{spec.expected_name}: warmed {spec.representative_tool} missing closed-world annotation"
                )
            warmed_index_result = await client.call_tool(spec.index_tool, {"include_schemas": True})
            warmed_index_payload = parse_meta_tool_result(
                warmed_index_result,
                label=f"{spec.expected_name}:{spec.index_tool}:warmed",
            )
            validate_index_catalog(spec, warmed_index_payload, registration_mode=registration_mode)
            if warmed_index_payload.get("count") != index_payload.get("count"):
                raise MetadataSmokeError(
                    f"{spec.expected_name}: warmed lazy index changed catalog size "
                    f"from {index_payload.get('count')} to {warmed_index_payload.get('count')}"
                )

        return (
            f"{spec.expected_name} "
            f"client={client_mode} "
            f"protocol={client.protocol_version} "
            f"mode={registration_mode} "
            f"{client.server_info.version} "
            f"{spec.expected_index_title} "
            f"tools={len(tools_result.tools)} "
            f"icons={len(client.server_info.icons or [])}"
        )


async def run_smoke_matrix(
    server_names: list[str],
    registration_modes: list[str],
    client_modes: list[str],
    *,
    use_current_env: bool,
) -> list[str]:
    """Run smoke cases and return summaries in case order.

    Offline cases run concurrently because they only target loopback. Live cases
    stay serial to avoid an authentication burst against real controllers.
    """
    cases = [
        (SERVER_SPECS[server_name], registration_mode, client_mode)
        for server_name in server_names
        for registration_mode in registration_modes
        for client_mode in client_modes
    ]
    results: dict[int, str] = {}
    concurrency = 1 if use_current_env else len(cases)
    limiter = anyio.CapacityLimiter(concurrency)

    async def run_case(index: int, spec: ServerSpec, registration_mode: str, client_mode: str) -> None:
        async with limiter:
            try:
                results[index] = await smoke_server(
                    spec,
                    registration_mode=registration_mode,
                    client_mode=client_mode,
                    use_current_env=use_current_env,
                )
            except Exception as exc:
                raise MetadataSmokeError(
                    f"{spec.expected_name}: metadata smoke failed for mode={registration_mode} client={client_mode}"
                ) from exc

    async with anyio.create_task_group() as task_group:
        for index, (spec, registration_mode, client_mode) in enumerate(cases):
            task_group.start_soon(run_case, index, spec, registration_mode, client_mode)

    return [results[index] for index in range(len(cases))]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--server",
        choices=[*SERVER_SPECS.keys(), "all"],
        default="all",
        help=(
            "Server to smoke test. Defaults to all offline-compatible servers "
            "(network, protect), or all servers with --use-current-env."
        ),
    )
    parser.add_argument(
        "--use-current-env",
        action="store_true",
        help="Use the current controller environment instead of offline dummy credentials.",
    )
    parser.add_argument(
        "--registration-mode",
        choices=[*REGISTRATION_MODES, "all"],
        default="lazy",
        help="Registration mode to smoke test. Use 'all' to cover lazy, eager, and meta_only.",
    )
    parser.add_argument(
        "--client-mode",
        choices=[*CLIENT_MODES, "all"],
        default="all",
        help="Handshake mode to smoke test. Defaults to current auto negotiation and legacy Initialize.",
    )
    return parser.parse_args()


async def main_async() -> None:
    args = parse_args()
    server_names = selected_server_names(server=args.server, use_current_env=args.use_current_env)
    registration_modes = list(REGISTRATION_MODES) if args.registration_mode == "all" else [args.registration_mode]
    client_modes = list(CLIENT_MODES) if args.client_mode == "all" else [args.client_mode]
    summaries = await run_smoke_matrix(
        server_names,
        registration_modes,
        client_modes,
        use_current_env=args.use_current_env,
    )
    for summary in summaries:
        print(summary)


def main() -> None:
    anyio.run(main_async)


if __name__ == "__main__":
    main()
