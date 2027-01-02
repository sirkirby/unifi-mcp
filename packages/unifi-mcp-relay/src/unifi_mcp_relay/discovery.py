"""MCP protocol tool discovery for local MCP servers.

Connects to local MCP servers via Streamable HTTP transport, runs the
MCP initialization handshake, discovers available tools, and builds a
tool catalog for relay registration.

Discovery strategy:
1. Initialize MCP session (initialize request + initialized notification)
2. List tools via tools/list
3. If a ``*_tool_index`` meta-tool is present, call it for the canonical catalog
4. Otherwise, use ``tools/list`` directly
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version

import aiohttp
from unifi_core.targeting import (
    CONSOLE_URI_VARIABLE,
    FAN_OUT,
    ConsoleIdentity,
    TargetRefused,
    is_console_handle,
    is_valid_site,
    split_console_resource_uri,
)
from unifi_mcp_shared.metadata import PROJECT_WEBSITE_URL, mcp_icons_for_server
from unifi_mcp_shared.protocol import DEFAULT_MCP_PROTOCOL_REVISION

from unifi_mcp_relay.policy import filter_relay_tools
from unifi_mcp_relay.protocol import ResourceInfo, ServerConsoles, ToolInfo

logger = logging.getLogger("unifi-mcp-relay")

LEGACY_MCP_PROTOCOL_REVISION = "2025-03-26"
SUPPORTED_MCP_PROTOCOL_REVISIONS = frozenset({DEFAULT_MCP_PROTOCOL_REVISION, LEGACY_MCP_PROTOCOL_REVISION})

# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------


@dataclass
class ServerInfo:
    """Discovered server metadata and tool catalog.

    ``key`` names the server to the worker, unique within this relay (the
    server's own name, numbered when two servers share it). ``consoles`` is the
    list the server's tool index publishes, or None when it publishes none (a
    single console). ``console_error`` says why its consoles cannot be used.
    ``legacy_console`` marks a server whose tools take ``console`` while its
    index lists no consoles: one that predates console publishing.
    """

    name: str
    url: str
    session_id: str | None = None
    protocol_version: str | None = None
    lazy_load_tool_name: str | None = None
    tools: list[ToolInfo] = field(default_factory=list)
    consoles: tuple[dict, ...] | None = None
    console_error: str | None = None
    legacy_console: bool = False
    key: str | None = None
    resources: tuple[ResourceInfo, ...] = ()

    @property
    def server_key(self) -> str:
        return self.key or self.name

    def registration(self) -> ServerConsoles:
        """This server as the worker sees it: its key and the consoles it serves."""
        return ServerConsoles(
            server=self.server_key,
            consoles=self.consoles,
            error=self.console_error,
            legacy_console=self.legacy_console,
            resources=self.resources,
        )


# ---------------------------------------------------------------------------
# MCP HTTP Client
# ---------------------------------------------------------------------------


class McpHttpClient:
    """Persistent aiohttp session for a single MCP server.

    Tracks the ``Mcp-Session-Id`` header across requests as required by
    the MCP Streamable HTTP transport spec.
    """

    def __init__(
        self,
        server_url: str,
        session_id: str | None = None,
        protocol_version: str | None = None,
        auth_token: str | None = None,
    ) -> None:
        self._base_url = server_url.rstrip("/") + "/mcp"
        self._auth_token = auth_token
        self._session: aiohttp.ClientSession | None = None
        self._session_id: str | None = session_id
        self._protocol_version: str | None = protocol_version
        self._request_id: int = 0
        self._recovery_lock = asyncio.Lock()

    @property
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def protocol_version(self) -> str | None:
        return self._protocol_version

    def _set_negotiated_protocol_version(self, value: str | None) -> None:
        if value is None:
            self._protocol_version = LEGACY_MCP_PROTOCOL_REVISION
            logger.info(
                "[discovery] Server omitted protocolVersion during initialize; using compatibility fallback %s",
                self._protocol_version,
            )
            return

        if value not in SUPPORTED_MCP_PROTOCOL_REVISIONS:
            raise RuntimeError(
                f"Unsupported MCP protocol version negotiated by server: {value!r}. "
                f"Supported versions: {sorted(SUPPORTED_MCP_PROTOCOL_REVISIONS)}"
            )

        self._protocol_version = value
        if value != DEFAULT_MCP_PROTOCOL_REVISION:
            logger.info(
                "[discovery] Server negotiated older MCP protocol version %s; preserving compatibility",
                value,
            )

    def _check_response(self, resp: aiohttp.ClientResponse) -> None:
        resp.raise_for_status()
        if 300 <= resp.status < 400:
            raise RuntimeError(f"{self._base_url} answered with a redirect; name the server's own address instead")

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    def _headers(self, *, include_protocol_version: bool) -> dict[str, str]:
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._auth_token:
            headers["Authorization"] = f"Bearer {self._auth_token}"
        if self._session_id:
            headers["MCP-Session-Id"] = self._session_id
        if include_protocol_version and self._protocol_version:
            headers["MCP-Protocol-Version"] = self._protocol_version
        return headers

    async def request(self, method: str, params: dict | None = None) -> dict:
        """Send a JSON-RPC request to the MCP server.

        Args:
            method: JSON-RPC method name (e.g., "initialize", "tools/list").
            params: Optional parameters dict.

        Returns:
            The ``result`` field from the JSON-RPC response.

        Raises:
            RuntimeError: If the server returns a JSON-RPC error.
            aiohttp.ClientError: On transport-level failures.
        """
        # Snapshot session state while no recovery handshake is in progress.
        async with self._recovery_lock:
            headers = self._headers(include_protocol_version=method != "initialize")
        try:
            return await self._request_once(method, params, headers)
        except aiohttp.ClientResponseError as exc:
            expired_id = headers.get("MCP-Session-Id")
            if exc.status != 404 or not expired_id or method == "initialize":
                raise

        # MCP session 404 means the request was rejected before dispatch.
        # Never replay a timeout, connection failure, or other HTTP error.
        async with self._recovery_lock:
            if self._session_id == expired_id:
                old_protocol = self._protocol_version
                self._session_id = None
                self._protocol_version = None
                try:
                    await self._request_once(
                        "initialize",
                        {
                            "protocolVersion": DEFAULT_MCP_PROTOCOL_REVISION,
                            "capabilities": {},
                            "clientInfo": _relay_client_info(),
                        },
                        self._headers(include_protocol_version=False),
                    )
                    await self.notify("notifications/initialized")
                except BaseException:
                    # Preserve the expired ID so a later call can recover again.
                    self._session_id = expired_id
                    self._protocol_version = old_protocol
                    raise
            headers = self._headers(include_protocol_version=True)
        return await self._request_once(method, params, headers)

    async def _request_once(self, method: str, params: dict | None, headers: dict[str, str]) -> dict:
        """Send once using a fixed session snapshot; never retry transport errors."""
        session = await self._ensure_session()
        self._request_id += 1

        payload: dict = {
            "jsonrpc": "2.0",
            "id": self._request_id,
            "method": method,
        }
        if params is not None:
            payload["params"] = params

        async with session.post(
            self._base_url,
            json=payload,
            headers=headers,
            # A redirect could carry the token to another server behind the same address.
            allow_redirects=self._auth_token is None,
        ) as resp:
            self._check_response(resp)

            # Handle both JSON and SSE response formats
            content_type = resp.headers.get("Content-Type", "")
            if "text/event-stream" in content_type:
                # Parse SSE: look for "event: message\ndata: {...}" lines
                text = await resp.text()
                data = None
                for line in text.strip().split("\n"):
                    if line.startswith("data: "):
                        import json as _json

                        data = _json.loads(line[6:])
                        break
                if data is None:
                    raise RuntimeError(f"No data line in SSE response: {text[:200]}")
            else:
                data = await resp.json()

        if "error" in data:
            raise RuntimeError(f"MCP error: {data['error']}")

        result = data.get("result", {})
        if method == "initialize":
            self._set_negotiated_protocol_version(result.get("protocolVersion"))
            self._session_id = resp.headers.get("mcp-session-id")

        return result

    async def notify(self, method: str, params: dict | None = None) -> None:
        """Send a JSON-RPC notification (no id, no response expected)."""
        session = await self._ensure_session()

        payload: dict = {
            "jsonrpc": "2.0",
            "method": method,
        }
        if params is not None:
            payload["params"] = params

        headers = self._headers(include_protocol_version=True)

        async with session.post(
            self._base_url,
            json=payload,
            headers=headers,
            # A redirect could carry the token to another server behind the same address.
            allow_redirects=self._auth_token is None,
        ) as resp:
            self._check_response(resp)

    async def close(self) -> None:
        """Close the underlying aiohttp session."""
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None


# ---------------------------------------------------------------------------
# Discovery helpers
# ---------------------------------------------------------------------------


def _relay_version() -> str:
    try:
        return version("unifi-mcp-relay")
    except PackageNotFoundError:  # pragma: no cover - package is installed in workspace tests
        return "0.0.0"


def _relay_client_info() -> dict:
    return {
        "name": "unifi-mcp-relay",
        "title": "UniFi MCP Relay",
        "version": _relay_version(),
        "websiteUrl": PROJECT_WEBSITE_URL,
        "icons": [icon.model_dump(by_alias=True, exclude_none=True) for icon in mcp_icons_for_server("relay")],
    }


def _extract_annotations(tool_data: dict) -> dict | None:
    """Extract MCP ToolAnnotations from a tools/list entry (eager mode fallback)."""
    annotations = tool_data.get("annotations")
    if annotations and isinstance(annotations, dict):
        return annotations
    return None


def _build_tools_from_index(index_result: dict, server_name: str) -> list[ToolInfo]:
    """Build ToolInfo list from a tool_index response."""
    tools = []
    for entry in index_result.get("tools", []):
        # tool_index returns schema as {"input": ...}, we want just the input schema
        schema = entry.get("schema", {})
        input_schema = schema.get("input") if isinstance(schema, dict) else None

        tools.append(
            ToolInfo(
                name=entry["name"],
                title=entry.get("title"),
                description=entry.get("description", ""),
                input_schema=input_schema,
                annotations=entry.get("annotations"),
                server_origin=server_name,
                permission_action=_declared(entry.get("permission_action")),
                risk=_declared(entry.get("risk")),
            )
        )
    return filter_relay_tools(tools)


def _declared(value: object) -> str | None:
    """A declared classification value as published; anything but text is no declaration."""
    return value if isinstance(value, str) else None


def _build_tools_from_list(tools_list: list[dict], server_name: str) -> list[ToolInfo]:
    """Build ToolInfo list from tools/list response (eager mode fallback)."""
    tools = []
    for entry in tools_list:
        tools.append(
            ToolInfo(
                name=entry["name"],
                title=entry.get("title"),
                description=entry.get("description", ""),
                input_schema=entry.get("inputSchema"),
                annotations=_extract_annotations(entry),
                server_origin=server_name,
            )
        )
    return filter_relay_tools(tools)


def _overlay_listed_metadata(
    indexed_tools: list[ToolInfo],
    listed_tools: list[dict],
    server_name: str,
) -> list[ToolInfo]:
    """Supplement indexed tools with metadata exposed directly by tools/list.

    Older eager servers may expose annotations and titles through tools/list but
    omit them from their index. The index remains canonical for membership and
    schemas while matching direct entries fill missing metadata.
    """
    listed_by_name = {tool.name: tool for tool in _build_tools_from_list(listed_tools, server_name)}
    merged_tools = []
    for indexed in indexed_tools:
        listed = listed_by_name.get(indexed.name)
        if listed is None:
            merged_tools.append(indexed)
            continue

        annotations = None
        if listed.annotations is not None or indexed.annotations is not None:
            annotations = {**(listed.annotations or {}), **(indexed.annotations or {})}

        merged_tools.append(
            ToolInfo(
                name=indexed.name,
                title=indexed.title or listed.title,
                description=indexed.description or listed.description,
                input_schema=indexed.input_schema or listed.input_schema,
                annotations=annotations,
                server_origin=indexed.server_origin,
                permission_action=indexed.permission_action,
                risk=indexed.risk,
            )
        )
    return merged_tools


def _schema_console_handles(tools: list[ToolInfo]) -> set[str]:
    """Every console handle the tools' ``console`` arguments accept, without the fan-out marker."""
    handles: set[str] = set()

    def collect(schema: object) -> None:
        if not isinstance(schema, dict):
            return
        for value in schema.get("enum") or ():
            if isinstance(value, str) and value != FAN_OUT:
                handles.add(value)
        for option in schema.get("anyOf") or ():
            collect(option)
        collect(schema.get("items"))

    for tool in tools:
        properties = (tool.input_schema or {}).get("properties")
        if isinstance(properties, dict) and "console" in properties:
            collect(properties["console"])
    return handles


def _schema_takes_console(tools: list[ToolInfo]) -> bool:
    return any(
        isinstance((tool.input_schema or {}).get("properties"), dict) and "console" in tool.input_schema["properties"]
        for tool in tools
    )


def server_consoles(published: object, tools: list[ToolInfo]) -> tuple[tuple[dict, ...] | None, str | None]:
    """The consoles a server serves, checked against its tool schemas: ``(consoles, error)``.

    The tool index's ``consoles`` list is the source; the ``console`` argument
    in the tool schemas is the cross-check. A server publishing more than one
    console must accept exactly those handles; one publishing a single console
    or none must take no ``console`` argument. Anything else is refused, never
    guessed: the error is registered so the worker reports it. A server whose
    index lists no consoles at all predates console publishing, which is not
    an error (see :func:`legacy_console_server`).
    """
    takes_console = _schema_takes_console(tools)
    if published is None:
        return None, None
    if not isinstance(published, list) or not published:
        return None, "the server's tool index lists its consoles in a form the relay cannot read"
    consoles: list[dict] = []
    for entry in published:
        if not isinstance(entry, dict) or not is_console_handle(entry.get("console")):
            return None, "the server's tool index lists a console without a valid name"
        handle = entry["console"]
        if any(existing["console"] == handle for existing in consoles):
            return None, f"the server's tool index lists console {handle!r} twice"
        identity = entry.get("identity")
        if identity is not None:
            try:
                identity = ConsoleIdentity.parse(identity).token
            except (TypeError, ValueError):
                return None, f"the server's tool index lists an invalid identity for console {handle!r}"
        site = entry.get("default_site")
        consoles.append(
            {"console": handle, "identity": identity, "default_site": site if is_valid_site(site) else None}
        )
    handles = {entry["console"] for entry in consoles}
    if len(consoles) > 1:
        if _schema_console_handles(tools) != handles or not takes_console:
            return None, "the consoles the server's tool index lists differ from the consoles its tools accept"
    elif takes_console:
        return None, "the server lists one console but its tools take a console argument"
    return tuple(consoles), None


def legacy_console_server(published: object, tools: list[ToolInfo]) -> bool:
    """Whether a server's tools take ``console`` while its index lists no consoles.

    Such a server predates console publishing: it serves its own consoles but
    does not say which. The worker routes it unchanged while it is the only
    console in a caller's view, and asks for an upgrade otherwise.
    """
    return published is None and _schema_takes_console(tools)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


# Enough pages for any server's resources; a server that keeps answering a
# cursor past this is listed as far as it got.
_MAX_LIST_PAGES = 20


async def _list_pages(client: McpHttpClient, method: str, key: str) -> list[dict]:
    """Every entry a paginated MCP list method returns, following nextCursor."""
    entries: list[dict] = []
    cursor: str | None = None
    for _ in range(_MAX_LIST_PAGES):
        result = await client.request(method, {"cursor": cursor} if cursor else None)
        page = result.get(key) if isinstance(result, dict) else None
        if isinstance(page, list):
            entries.extend(entry for entry in page if isinstance(entry, dict))
        cursor = result.get("nextCursor") if isinstance(result, dict) else None
        if not isinstance(cursor, str) or not cursor:
            break
    return entries


def _resource_entry(entry: dict, uri_key: str) -> tuple[str | None, ResourceInfo] | None:
    """An entry by its own URI, and the console it named; None for one the worker could not serve."""
    raw = entry.get(uri_key)
    name = entry.get("name")
    if not isinstance(raw, str) or not isinstance(name, str) or not name:
        return None
    try:
        console, uri = split_console_resource_uri(raw)
    except TargetRefused:
        return None
    if console is not None and console != CONSOLE_URI_VARIABLE:
        # A concrete per-console entry carries its console after the name.
        name = name.removesuffix(f" ({console})")

    def text(key: str) -> str | None:
        value = entry.get(key)
        return value if isinstance(value, str) else None

    def mapping(key: str) -> dict | None:
        value = entry.get(key)
        return value if isinstance(value, dict) else None

    return console, ResourceInfo(
        uri=uri,
        name=name,
        template="{" in uri,
        title=text("title"),
        description=text("description"),
        mime_type=text("mimeType"),
        annotations=mapping("annotations"),
        meta=mapping("_meta"),
    )


def resources_by_own_uri(listed: list[dict], templates: list[dict]) -> tuple[ResourceInfo, ...]:
    """A server's resources, one entry per resource by its own URI, in URI order.

    A server with several consoles lists each fixed resource once per console
    and every resource as a ``{console}`` template; they collapse to one entry.
    An entry that names no console, or the template, describes the resource
    best (its name carries no console), so it is preferred.
    """
    chosen: dict[str, tuple[bool, ResourceInfo]] = {}
    entries = [_resource_entry(entry, "uri") for entry in listed]
    entries += [_resource_entry(entry, "uriTemplate") for entry in templates]
    for found in entries:
        if found is None:
            continue
        console, resource = found
        general = console is None or console == CONSOLE_URI_VARIABLE
        current = chosen.get(resource.uri)
        if current is None or (general and not current[0]):
            chosen[resource.uri] = (general, resource)
    return tuple(resource for _, resource in sorted(chosen.values(), key=lambda item: item[1].uri))


async def _list_or_nothing(client: McpHttpClient, method: str, key: str, server_name: str) -> list[dict]:
    """One list method's entries, or none when it fails: the other list still counts."""
    try:
        return await _list_pages(client, method, key)
    except Exception as exc:
        logger.info("[discovery] %s answered no %s (%s)", server_name, method, type(exc).__name__)
        return []


async def discover_resources(client: McpHttpClient, server_name: str) -> tuple[ResourceInfo, ...]:
    """The resources a server serves, or none when it serves none or cannot list them.

    Never fails discovery: a server's tools are registered whatever its
    resources do. Fixed resources and templates are listed independently, so
    one list failing keeps the other. URIs are not logged: some carry
    identifiers.
    """
    listed = await _list_or_nothing(client, "resources/list", "resources", server_name)
    templates = await _list_or_nothing(client, "resources/templates/list", "resourceTemplates", server_name)
    resources = resources_by_own_uri(listed, templates)
    if resources:
        logger.info("[discovery] Discovered %d resource(s) from %s", len(resources), server_name)
    return resources


async def discover_tools(server_url: str, auth_token: str | None = None) -> ServerInfo | None:
    """Discover tools from a single MCP server using the MCP protocol.

    Performs the full MCP handshake:
    1. ``initialize`` — establish session, learn server capabilities
    2. ``tools/list`` — get registered tools (may be meta-tools only in lazy mode)
    3. Call a ``*_tool_index`` tool for the canonical catalog when available;
       otherwise use ``tools/list`` directly

    Args:
        server_url: Base URL of the MCP server (e.g., ``http://localhost:3000``).
        auth_token: Bearer token the server asks for, if it asks for one.

    Returns:
        ServerInfo with discovered tools, or None on failure.
    """
    client = McpHttpClient(server_url, auth_token=auth_token)
    try:
        # Step 1: Initialize
        init_result = await client.request(
            "initialize",
            {
                "protocolVersion": DEFAULT_MCP_PROTOCOL_REVISION,
                "capabilities": {},
                "clientInfo": _relay_client_info(),
            },
        )

        server_name = init_result.get("serverInfo", {}).get("name", "unknown")

        # Send initialized notification
        try:
            await client.notify("notifications/initialized")
        except (aiohttp.ClientError, ConnectionError, OSError) as exc:
            logger.debug("[discovery] Server did not accept initialized notification: %s", exc)
        except Exception as exc:
            logger.warning("[discovery] Unexpected error sending initialized notification to %s: %s", server_url, exc)

        # Step 2: List tools
        list_result = await client.request("tools/list")
        listed_tools = list_result.get("tools", [])

        # Step 3: Look for a *_tool_index meta-tool (suffix match)
        tool_index_name = None
        lazy_load_tool_name = None
        for tool in listed_tools:
            tool_name = tool.get("name", "")
            if tool_name.endswith("_tool_index"):
                tool_index_name = tool_name
            elif tool_name.endswith("_load_tools"):
                lazy_load_tool_name = tool_name
            if tool_index_name and lazy_load_tool_name:
                break

        # Lazy servers expose direct tools after they are loaded, so direct-tool
        # presence cannot distinguish eager mode from a warmed lazy server.
        # Keep the index canonical whenever the server provides one.
        use_tool_index = tool_index_name is not None
        index_data: dict | None = None

        if use_tool_index:
            # Lazy/meta-only mode: call the tool_index for the full catalog
            logger.info("[discovery] Found tool index '%s' on %s, fetching full catalog", tool_index_name, server_name)
            call_result = await client.request(
                "tools/call", {"name": tool_index_name, "arguments": {"include_schemas": True}}
            )

            # Parse the tool_index response (content[0].text is JSON)
            content = call_result.get("content", [])
            if content and content[0].get("type") == "text":
                index_data = json.loads(content[0]["text"])
                if not isinstance(index_data, dict):
                    raise RuntimeError("tool index response is not an object")
                indexed_tools = _build_tools_from_index(index_data, server_name)
                tools = _overlay_listed_metadata(indexed_tools, listed_tools, server_name)
            else:
                logger.warning("[discovery] Unexpected tool_index response from %s", server_name)
                tools = _build_tools_from_list(listed_tools, server_name)
        else:
            # A server without an index exposes its catalog through tools/list.
            logger.info("[discovery] No tool index found on %s, using tools/list directly", server_name)
            tools = _build_tools_from_list(listed_tools, server_name)

        resources = await discover_resources(client, server_name)

        published = index_data.get("consoles") if index_data is not None else None
        consoles, console_error = server_consoles(published, tools)
        legacy_console = legacy_console_server(published, tools)
        if console_error is not None:
            logger.error("[discovery] %s: %s", server_name, console_error)
        elif legacy_console:
            logger.warning(
                "[discovery] %s takes a console argument but lists no consoles; upgrade it so the worker can "
                "route to its consoles when an agent sees more than one",
                server_name,
            )
        info = ServerInfo(
            name=server_name,
            url=server_url,
            session_id=client.session_id,
            protocol_version=client.protocol_version,
            lazy_load_tool_name=lazy_load_tool_name if use_tool_index else None,
            tools=tools,
            consoles=consoles,
            console_error=console_error,
            legacy_console=legacy_console,
            resources=resources,
        )
        logger.info("[discovery] Discovered %d tools from %s (%s)", len(tools), server_name, server_url)
        return info

    except aiohttp.ClientResponseError as e:
        if e.status != 401:
            logger.error("[discovery] Failed to discover tools from %s: HTTP %s", server_url, e.status)
            return None
        logger.error(
            "[discovery] %s refused the relay's token. Set UNIFI_RELAY_SERVER_TOKENS to the token that server's "
            "UNIFI_MCP_HTTP_AUTH_TOKEN names.",
            server_url,
        )
        return None
    except (aiohttp.ClientError, ConnectionError, OSError, asyncio.TimeoutError) as e:
        logger.error("[discovery] Failed to discover tools from %s (transient): %s", server_url, e)
        return None
    except Exception as e:
        logger.error(
            "[discovery] Failed to discover tools from %s (possibly misconfigured): %s",
            server_url,
            e,
            exc_info=True,
        )
        return None
    finally:
        await client.close()


async def discover_all(server_urls: list[str], tokens: dict[str, str] | None = None) -> list[ServerInfo]:
    """Discover tools from multiple MCP servers concurrently.

    Args:
        server_urls: List of MCP server base URLs.
        tokens: Bearer token by server URL, for servers that ask for one.

    Returns:
        List of successfully discovered ServerInfo objects.
        Failed discoveries are logged and excluded.
    """
    results = await asyncio.gather(
        *(discover_tools(url, (tokens or {}).get(url)) for url in server_urls),
        return_exceptions=True,
    )

    servers: list[ServerInfo] = []
    for i, result in enumerate(results):
        if isinstance(result, Exception):
            logger.error("[discovery] Server %s failed: %s", server_urls[i], result)
        elif result is not None:
            servers.append(result)
        else:
            logger.warning("[discovery] Server %s returned no results", server_urls[i])

    assign_server_keys(servers)
    logger.info("[discovery] Discovered %d/%d servers successfully", len(servers), len(server_urls))
    return servers


def assign_server_keys(servers: list[ServerInfo]) -> None:
    """Give each server a key unique within this relay and stamp it on its tools.

    A server keeps its own name; a second server with the same name becomes
    ``<name>#2``, in configuration order, so the worker can route a call to
    exactly one of them.
    """
    seen: dict[str, int] = {}
    for info in servers:
        count = seen.get(info.name, 0) + 1
        seen[info.name] = count
        info.key = info.name if count == 1 else f"{info.name}#{count}"
        for tool in info.tools:
            tool.server_origin = info.key
