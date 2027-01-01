"""Shared UniFi MCP server boundary."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ResourceNotFoundError
from mcp.server.transport_security import TransportSecuritySettings

from unifi_mcp_shared.console_resources import unrouted_resource_refusal
from unifi_mcp_shared.protocol import get_request_protocol_revision, request_is_from_relay
from unifi_mcp_shared.response_policy import MCPContentMode
from unifi_mcp_shared.response_serialization import serialize_call_tool_result
from unifi_mcp_shared.strict_dispatch import StrictKwargFastMCP

_DEFAULT_ALLOWED_HOSTS = "localhost,127.0.0.1"


class UniFiMCPServer(StrictKwargFastMCP):
    """Apply UniFi response policy after strict FastMCP dispatch."""

    def __init__(
        self,
        *args: Any,
        mcp_content_mode: MCPContentMode = "adaptive",
        **kwargs: Any,
    ) -> None:
        transport_security = kwargs.pop("transport_security", None)
        self._unlisted_tools: set[str] = set()
        super().__init__(*args, **kwargs)
        self._mcp_content_mode = mcp_content_mode
        self.transport_security = _normalize_transport_security(transport_security)

    def unlist_tool(self, name: str) -> None:
        """Keep answering a registered tool by name without offering it in tools/list."""
        self._unlisted_tools.add(name)
        self.accept_unmanifested(name)

    def accept_unmanifested(self, name: str) -> None:
        """Answer a registered tool that the manifest leaves out, checking its arguments by the tool itself.

        Without them, strict dispatch would refuse the call when more than one console is configured.
        """
        tool = self._tool_manager.get_tool(name)
        if tool is None:
            raise ValueError(f"{name} must be registered first")
        self._allowed_kwargs.setdefault(name, frozenset(tool.parameters.get("properties", {})))

    def list_again(self, name: str) -> None:
        """Offer a tool in tools/list that :meth:`unlist_tool` took out of it."""
        self._unlisted_tools.discard(name)

    @contextmanager
    def registering_unlisted(self) -> Iterator[None]:
        """Unlist every tool registered inside the block.

        The block must not await: a tool that another task registers meanwhile
        would be unlisted with them.
        """
        before = self._registered_tools()
        try:
            yield
        finally:
            for name in self._registered_tools() - before:
                self.unlist_tool(name)

    def _registered_tools(self) -> set[str]:
        return {tool.name for tool in self._tool_manager.list_tools()}

    async def list_tools(self) -> list[Any]:
        return [tool for tool in await super().list_tools() if tool.name not in self._unlisted_tools]

    async def read_resource(self, uri: Any, context: Context | None = None) -> Any:
        """Read a resource; a miss with several consoles is refused with Core's code when it can be."""
        try:
            return await super().read_resource(uri, context)
        except ResourceNotFoundError:
            refusal = unrouted_resource_refusal(str(uri))
            if refusal is None:
                raise
            raise refusal from None

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Context | None = None,
    ) -> Any:
        result = await super().call_tool(name, arguments, context=context)
        return serialize_call_tool_result(
            result,
            mode=self._mcp_content_mode,
            protocol_revision=get_request_protocol_revision(context),
            tool_name=name,
            # The relay's worker does that, as the last one before the bot.
            attach_pictures=not request_is_from_relay(context),
        )


def resolve_allowed_hosts(
    configured_hosts: str | None,
    *,
    override_hosts: str | None = None,
    internal_hosts: str | None = None,
) -> list[str]:
    """Resolve operator hosts, optional deployment override, and required internal hosts."""
    operator_hosts = configured_hosts if override_hosts is None else override_hosts
    configured = _DEFAULT_ALLOWED_HOSTS if operator_hosts is None else operator_hosts
    values = configured.split(",")
    if internal_hosts:
        values.extend(internal_hosts.split(","))
    return list(dict.fromkeys(value.strip() for value in values if value.strip()))


def _normalize_transport_security(
    settings: TransportSecuritySettings | None,
) -> TransportSecuritySettings | None:
    """Normalize v1-style bare hosts for the SDK v2 host-and-port matcher."""
    if settings is None:
        return None

    if settings.enable_dns_rebinding_protection:
        for host in settings.allowed_hosts:
            if _matches_no_host(host):
                raise ValueError(
                    f"UNIFI_MCP_ALLOWED_HOSTS entry {host!r} matches no host: the MCP SDK "
                    f"has no wildcard, so the check would refuse every request. Name the "
                    f"hosts your proxy sends, or set "
                    f"UNIFI_MCP_ENABLE_DNS_REBINDING_PROTECTION=false to turn the Host "
                    f"check off deliberately."
                )

    allowed_hosts: list[str] = []
    for host in settings.allowed_hosts:
        for value in _normalize_allowed_host(host):
            if value not in allowed_hosts:
                allowed_hosts.append(value)
    return settings.model_copy(update={"allowed_hosts": allowed_hosts})


def _matches_no_host(host: str) -> bool:
    """Report whether an entry can never match a real Host header.

    The SDK matches an entry either exactly or, for "name:*", as a "name:"
    prefix; it has no other wildcard. A Host header never contains "*", so any
    "*" left after dropping a ":*" port suffix ("*", "*.example.com", "mcp.*",
    "*:8443") makes the entry match only that literal string, as does an empty
    name.
    """
    value = host.strip()
    base = value[:-2] if value.endswith(":*") else value
    return "*" in base or not base.strip(":")


def _normalize_allowed_host(host: str) -> list[str]:
    """Expand one v1-style allowlist entry into the SDK v2 patterns it meant.

    A bare entry ("name", "[::1]") allowed that host on any port *and* with no
    port at all. SDK v2 matches "name:*" only against a Host header that carries
    a port, so the bare form is kept alongside it: reverse proxies and gateways
    commonly forward the hostname without a port.
    """
    value = host.strip()
    if not value or value == "*":
        return [value]
    if value.startswith("["):
        return [value] if "]:" in value else [value, f"{value}:*"]
    if value.count(":") > 1:
        return [f"[{value}]", f"[{value}]:*"]
    if ":" in value:
        return [value]
    return [value, f"{value}:*"]
