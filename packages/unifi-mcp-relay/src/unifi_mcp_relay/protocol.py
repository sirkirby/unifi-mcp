"""WebSocket protocol message types for relay communication."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field

logger = logging.getLogger("unifi-mcp-relay")

PROTOCOL_VERSION = 1
# Capabilities this relay announces. ``console_targeting_v1``: each tool carries
# its declared permission_action and risk, registration lists every local
# server with the consoles it serves, and a tool_call may name the server.
# ``resources_v1``: each registered server lists the MCP resources it serves,
# by their own URI, and the worker may send resource_read to one server.
CONSOLE_TARGETING_CAPABILITY = "console_targeting_v1"
RESOURCES_CAPABILITY = "resources_v1"
RELAY_CAPABILITIES = ("fan_out_v1", CONSOLE_TARGETING_CAPABILITY, RESOURCES_CAPABILITY)


@dataclass
class ToolInfo:
    """Tool metadata sent during registration.

    ``server_origin`` is the key of the local server that serves the tool,
    unique within this relay. ``permission_action`` and ``risk`` are the tool's
    declared classification, as its server's tool index publishes them.
    """

    name: str
    description: str
    title: str | None = None
    input_schema: dict | None = None
    annotations: dict | None = None
    server_origin: str | None = None
    permission_action: str | None = None
    risk: str | None = None


@dataclass(frozen=True)
class ResourceInfo:
    """One MCP resource a local server serves, by the resource's own URI.

    ``uri`` never names a console: a server with several consoles serves it
    under each one's ``consoles/<handle>/`` URI, and the worker names the
    console itself (Core's rule, :mod:`unifi_core.targeting.resources`).
    ``template`` is true when ``uri`` is an RFC 6570 template.
    """

    uri: str
    name: str
    template: bool = False
    title: str | None = None
    description: str | None = None
    mime_type: str | None = None
    annotations: dict | None = None
    meta: dict | None = None

    def to_wire(self) -> dict:
        data: dict = {"uri": self.uri, "name": self.name, "template": self.template}
        for key, value in (
            ("title", self.title),
            ("description", self.description),
            ("mimeType", self.mime_type),
            ("annotations", self.annotations),
            ("_meta", self.meta),
        ):
            if value is not None:
                data[key] = value
        return data


@dataclass(frozen=True)
class ServerConsoles:
    """One local server and the consoles it serves, as registered with the worker.

    ``consoles`` is the server's published list (each ``console`` handle, its
    recorded ``identity`` and ``default_site``), or None for a server that
    publishes none: a single console the worker names after the location.
    ``error`` says why the server's consoles cannot be used; the worker reports
    it and routes nothing to them. ``legacy_console`` marks a server whose
    tools take ``console`` but whose index lists none (one older than console
    publishing): the worker routes it as before while it is the only console in
    view, and asks for the server to be upgraded otherwise. ``resources`` are
    the MCP resources it serves, sent only when there are any.
    """

    server: str
    consoles: tuple[dict, ...] | None = None
    error: str | None = None
    legacy_console: bool = False
    resources: tuple[ResourceInfo, ...] = ()

    def to_wire(self) -> dict:
        data: dict = {"server": self.server, "consoles": None if self.consoles is None else list(self.consoles)}
        if self.error is not None:
            data["error"] = self.error
        if self.legacy_console:
            data["legacy_console"] = True
        if self.resources:
            data["resources"] = [resource.to_wire() for resource in self.resources]
        return data


# --- Outbound messages (relay -> worker) ---


@dataclass
class RegisterMessage:
    """Sent on connect to authenticate and register tools."""

    token: str
    location_name: str
    tools: list[ToolInfo] = field(default_factory=list)
    servers: list[ServerConsoles] = field(default_factory=list)
    capabilities: list[str] = field(default_factory=lambda: list(RELAY_CAPABILITIES))

    def to_json(self) -> str:
        data = {
            "type": "register",
            "protocol_version": PROTOCOL_VERSION,
            "token": self.token,
            "location_name": self.location_name,
            "tools": [asdict(t) for t in self.tools],
            "servers": [server.to_wire() for server in self.servers],
            "capabilities": self.capabilities,
        }
        return json.dumps(data)


@dataclass
class ToolResultMessage:
    """Response to a tool_call from the worker."""

    call_id: str
    result: dict | None = None
    error: str | None = None

    def to_json(self) -> str:
        data: dict = {"type": "tool_result", "call_id": self.call_id}
        if self.error is not None:
            data["error"] = self.error
        else:
            data["result"] = self.result
        return json.dumps(data)


@dataclass
class CatalogUpdateMessage:
    """Sent when periodic refresh detects tool catalog changes."""

    tools: list[ToolInfo] = field(default_factory=list)
    servers: list[ServerConsoles] = field(default_factory=list)
    capabilities: list[str] = field(default_factory=lambda: list(RELAY_CAPABILITIES))

    def to_json(self) -> str:
        data = {
            "type": "catalog_update",
            "tools": [asdict(t) for t in self.tools],
            "servers": [server.to_wire() for server in self.servers],
            "capabilities": self.capabilities,
        }
        return json.dumps(data)


@dataclass
class ResourceResultMessage:
    """Response to a resource_read: the server's resources/read result, or why it failed."""

    call_id: str
    result: dict | None = None
    error: str | None = None

    def to_json(self) -> str:
        data: dict = {"type": "resource_result", "call_id": self.call_id}
        if self.error is not None:
            data["error"] = self.error
        else:
            data["result"] = self.result
        return json.dumps(data)


@dataclass
class HeartbeatAckMessage:
    """Pong response to worker heartbeat."""

    def to_json(self) -> str:
        return json.dumps({"type": "heartbeat_ack"})


# --- Inbound messages (worker -> relay) ---


@dataclass
class RegisteredMessage:
    """Confirmation of successful registration."""

    location_id: str
    location_name: str


@dataclass
class ToolCallMessage:
    """Tool invocation forwarded from cloud agent via worker.

    ``server`` names the local server that must run it (a ``server_origin``
    from registration); None lets the relay pick the server by tool name.
    """

    call_id: str
    tool_name: str
    arguments: dict = field(default_factory=dict)
    timeout_ms: int = 30000
    server: str | None = None


@dataclass
class ResourceReadMessage:
    """A resource read the worker routed to one local server, with the URI that server serves."""

    call_id: str
    uri: str
    server: str
    timeout_ms: int = 30000


@dataclass
class HeartbeatMessage:
    """Ping from worker."""

    pass


@dataclass
class ErrorMessage:
    """Error notification from worker."""

    message: str
    code: str | None = None


def parse_message(
    raw: str,
) -> RegisteredMessage | ToolCallMessage | ResourceReadMessage | HeartbeatMessage | ErrorMessage | None:
    """Parse an inbound WebSocket message from the worker."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("[protocol] Failed to parse message: %s", raw[:200])
        return None

    msg_type = data.get("type")
    try:
        if msg_type == "registered":
            return RegisteredMessage(location_id=data["location_id"], location_name=data["location_name"])
        elif msg_type == "tool_call":
            return ToolCallMessage(
                call_id=data["call_id"],
                tool_name=data["tool_name"],
                arguments=data.get("arguments", {}),
                timeout_ms=data.get("timeout_ms", 30000),
                server=data.get("server"),
            )
        elif msg_type == "resource_read":
            uri, server = data["uri"], data["server"]
            if not isinstance(uri, str) or not isinstance(server, str):
                logger.warning("[protocol] Malformed 'resource_read' message: uri and server must be text")
                return None
            return ResourceReadMessage(
                call_id=data["call_id"], uri=uri, server=server, timeout_ms=data.get("timeout_ms", 30000)
            )
        elif msg_type == "heartbeat":
            return HeartbeatMessage()
        elif msg_type == "error":
            return ErrorMessage(message=data.get("message", "Unknown error"), code=data.get("code"))
        else:
            logger.debug("[protocol] Unknown message type: %s", msg_type)
            return None
    except KeyError as e:
        logger.warning("[protocol] Malformed '%s' message, missing key: %s", msg_type, e)
        return None
