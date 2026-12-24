"""Main orchestrator for the UniFi MCP Relay.

Coordinates discovery, forwarding, and the relay client lifecycle.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from unifi_mcp_relay.client import RelayClient
from unifi_mcp_relay.config import RelayConfig
from unifi_mcp_relay.discovery import ServerInfo, discover_all
from unifi_mcp_relay.forwarder import RelayBatchJobs, ToolForwarder
from unifi_mcp_relay.policy import filter_relay_tools, relay_call_rejection
from unifi_mcp_relay.protocol import ServerConsoles, ToolInfo

logger = logging.getLogger("unifi-mcp-relay")


class DiscoveryNotReadyError(RuntimeError):
    """Raised when configured local MCP servers are not ready for relay registration."""


def _catalog_snapshot(
    tools: list[ToolInfo], servers: list[ServerConsoles] | None = None
) -> tuple[tuple[ToolInfo, ...], tuple[ServerConsoles, ...]]:
    """Return an order-independent snapshot of tools, plus the servers and their consoles, for comparison."""
    return (
        tuple(sorted(tools, key=lambda tool: (tool.server_origin or "", tool.name))),
        tuple(servers or ()),
    )


class RelaySidecar:
    """Top-level orchestrator that wires discovery, forwarding, and the relay client together."""

    def __init__(self, config: RelayConfig) -> None:
        self._config = config
        self._client = RelayClient(config)
        self._forwarder: ToolForwarder | None = None
        # Shared by replacement forwarders, including completions of in-flight
        # calls on the old one. Never shared across separate relay instances.
        self._batch_jobs: RelayBatchJobs = {}
        self._catalog: list[ToolInfo] = []
        self._servers: list[ServerConsoles] = []
        self._advertised_catalog: tuple[tuple[ToolInfo, ...], tuple[ServerConsoles, ...]] = ((), ())
        self._refresh_task: asyncio.Task | None = None
        # Replaced forwarders still finishing calls, by the task that closes each.
        self._retiring: dict[asyncio.Task[None], ToolForwarder] = {}
        self._running: bool = False

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _discover_catalog(self) -> list[ToolInfo]:
        """Run discovery against all configured servers and build a flat tool list.

        Creates a new ToolForwarder, opens its HTTP sessions, and returns the
        flat list of ToolInfo objects discovered across all servers.
        """
        servers: list[ServerInfo] = await discover_all(self._config.servers, self._config.server_tokens)
        if len(servers) != len(self._config.servers):
            raise DiscoveryNotReadyError(
                f"discovered {len(servers)}/{len(self._config.servers)} configured local MCP server(s)"
            )

        catalog: list[ToolInfo] = []
        for info in servers:
            catalog.extend(filter_relay_tools(info.tools))
        if not catalog:
            raise DiscoveryNotReadyError("configured local MCP servers returned an empty tool catalog")

        forwarder = ToolForwarder(servers, batch_jobs=self._batch_jobs, tokens=self._config.server_tokens)
        await forwarder.open()

        # Replace the old forwarder only after the new one is ready, so a
        # transient discovery failure cannot drop an active catalog.
        replaced, self._forwarder = self._forwarder, forwarder
        if replaced is not None:
            task = asyncio.create_task(self._retire(replaced))
            self._retiring[task] = replaced
            task.add_done_callback(self._retired)

        self._catalog = catalog
        self._servers = [info.registration() for info in servers]
        logger.info("[main] Built catalog with %d tools from %d server(s)", len(catalog), len(servers))
        return catalog

    @staticmethod
    async def _retire(forwarder: ToolForwarder) -> None:
        """Close a replaced forwarder once its calls have finished.

        Closing it under a running call would report a failure for a change
        the server goes on to make.
        """
        await forwarder.wait_idle()
        try:
            await forwarder.close()
        except Exception as exc:
            logger.warning("[main] Error closing old forwarder: %s", exc)

    def _retired(self, task: asyncio.Task[None]) -> None:
        """Forget a forwarder that was closed; shutdown closes one whose task was cancelled."""
        if not task.cancelled():
            self._retiring.pop(task, None)

    async def _close_retiring(self) -> None:
        """Close every replaced forwarder now, without waiting for its calls."""
        retiring, self._retiring = self._retiring, {}
        for task in retiring:
            task.cancel()
        await asyncio.gather(*retiring, return_exceptions=True)
        # A cancelled task may not have started, or may have been stopped while closing.
        for forwarder in retiring.values():
            try:
                await forwarder.close()
            except Exception as exc:
                logger.debug("[main] Error closing old forwarder during shutdown: %s", exc)

    async def _wait_for_startup_catalog(self) -> list[ToolInfo]:
        """Wait until all configured local servers are ready before registering with the relay."""
        delay = min(5, max(1, self._config.reconnect_max_delay))
        attempt = 0
        while self._running:
            attempt += 1
            try:
                return await self._discover_catalog()
            except DiscoveryNotReadyError as exc:
                logger.warning(
                    "[main] Local MCP servers not ready for relay registration (attempt %d): %s; retrying in %ds",
                    attempt,
                    exc,
                    delay,
                )
                await asyncio.sleep(delay)
            except Exception as exc:
                logger.error(
                    "[main] Startup discovery failed before relay registration (attempt %d): %s; retrying in %ds",
                    attempt,
                    exc,
                    delay,
                    exc_info=True,
                )
                await asyncio.sleep(delay)
        raise asyncio.CancelledError

    async def _handle_tool_call(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        server: object = None,
    ) -> tuple[Any | None, str | None]:
        """Delegate a tool call to the forwarder, or handle relay-native tools.

        *server* is the local server the worker routed the call to; None lets
        the forwarder pick by tool name.

        Returns:
            ``(result, None)`` on success, ``(None, error_string)`` on failure.
        """
        if self._forwarder is None:
            return None, "Forwarder not initialized"

        rejection = relay_call_rejection(tool_name, arguments)
        if rejection is not None:
            return None, rejection

        outcome = (
            await self._forwarder.forward_with_error(tool_name, arguments)
            if server is None
            else await self._forwarder.forward_with_error(tool_name, arguments, server=server)
        )
        if isinstance(outcome, str):
            # forward_with_error returns a string on error
            return None, outcome
        return outcome, None

    async def _handle_resource_read(self, uri: str, server: str) -> tuple[dict | None, str | None]:
        """Read a resource from the one server the worker named.

        Returns:
            ``(result, None)`` on success, ``(None, error_string)`` on failure.
        """
        if self._forwarder is None:
            return None, "Forwarder not initialized"
        outcome = await self._forwarder.read_resource(uri, server)
        if isinstance(outcome, str):
            return None, outcome
        return outcome, None

    async def _refresh_loop(self) -> None:
        """Periodically re-discover the tool catalog and push updates to the worker."""
        while self._running:
            await asyncio.sleep(self._config.refresh_interval)
            if not self._running:
                break

            logger.info("[main] Refresh: re-discovering tool catalog...")
            try:
                await self._discover_catalog()
                new_catalog = _catalog_snapshot(self._catalog, self._servers)

                if self._advertised_catalog != new_catalog:
                    sent = await self._client.send_catalog_update(self._catalog, self._servers)
                    if sent:
                        self._advertised_catalog = new_catalog
                        logger.info("[main] Sent catalog_update with %d tools", len(self._catalog))
                    else:
                        logger.warning("[main] Could not send catalog_update: client not connected")
                else:
                    logger.debug("[main] Catalog unchanged after refresh")
            except DiscoveryNotReadyError as exc:
                logger.warning(
                    "[main] Refresh skipped; keeping existing catalog because discovery is not ready: %s",
                    exc,
                )
            except Exception as exc:
                logger.error("[main] Refresh failed: %s", exc, exc_info=True)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run(self) -> None:
        """Main lifecycle: discover → start refresh task → run client.

        Cleans up all resources on exit.
        """
        self._running = True

        try:
            catalog = await self._wait_for_startup_catalog()
            self._advertised_catalog = _catalog_snapshot(catalog, self._servers)

            self._refresh_task = asyncio.create_task(self._refresh_loop())

            await self._client.run(
                tools=catalog,
                tool_call_handler=self._handle_tool_call,
                catalog_provider=lambda: self._catalog,
                servers_provider=lambda: self._servers,
                resource_read_handler=self._handle_resource_read,
            )
        finally:
            self._running = False

            if self._refresh_task is not None and not self._refresh_task.done():
                self._refresh_task.cancel()
                try:
                    await self._refresh_task
                except asyncio.CancelledError:
                    pass
                self._refresh_task = None

            await self._close_retiring()

            if self._forwarder is not None:
                try:
                    await self._forwarder.close()
                except Exception as exc:
                    logger.debug("[main] Error closing forwarder during shutdown: %s", exc)
                self._forwarder = None

            logger.info("[main] Shutdown complete")

    async def stop(self) -> None:
        """Graceful shutdown: stop the refresh loop and the relay client."""
        self._running = False
        await self._client.stop()
