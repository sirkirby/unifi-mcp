"""WebSocket client that connects to the Cloudflare Worker relay."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Awaitable, Callable
from pathlib import Path

import websockets
from websockets.connection import State as WsState

from unifi_mcp_relay.config import RelayConfig
from unifi_mcp_relay.protocol import (
    CatalogUpdateMessage,
    ErrorMessage,
    HeartbeatAckMessage,
    HeartbeatMessage,
    RegisteredMessage,
    RegisterMessage,
    ResourceReadMessage,
    ResourceResultMessage,
    ServerConsoles,
    ToolCallMessage,
    ToolInfo,
    ToolResultMessage,
    parse_message,
)

logger = logging.getLogger("unifi-mcp-relay")

# Handler type: takes (tool_name, arguments) and, when the worker names one, server=<key>;
# returns (result, None) or (None, error_string)
ToolCallHandler = Callable[..., Awaitable[tuple[dict | None, str | None]]]
# Handler type: takes (uri, server); returns (result, None) or (None, error_string)
ResourceReadHandler = Callable[[str, str], Awaitable[tuple[dict | None, str | None]]]

# Auth-related close codes that should stop reconnection
_AUTH_FAILURE_CODES = {4001, 4003}


class RelayClient:
    """WebSocket client that connects to the relay worker, registers tools,
    handles heartbeats, forwards tool calls, and reconnects on failure."""

    def __init__(self, config: RelayConfig) -> None:
        self._config = config
        self._ws_url = self._build_ws_url(config.relay_url)
        self._ws: object | None = None
        self._location_id: str | None = None
        self._tool_call_handler: ToolCallHandler | None = None
        self._resource_read_handler: ResourceReadHandler | None = None
        self._running: bool = False
        self._pending_tasks: set[asyncio.Task] = set()

    def _report(self, state: str) -> None:
        """Record ``connecting``, ``connected``, ``offline`` or ``refused`` in the status file, if one is set."""
        if self._config.status_file is None:
            return
        path = Path(self._config.status_file)
        staged = path.with_suffix(".new")
        try:
            staged.write_text(json.dumps({"state": state, "pid": os.getpid()}))
            staged.replace(path)
        except OSError as exc:
            logger.warning("[client] Cannot write the status file: %s", exc)

    @staticmethod
    def _build_ws_url(relay_url: str) -> str:
        """Convert relay HTTP URL to WebSocket URL with /ws path."""
        url = relay_url.rstrip("/")
        if url.startswith("https://"):
            url = "wss://" + url[len("https://") :]
        elif url.startswith("http://"):
            url = "ws://" + url[len("http://") :]
        else:
            raise ValueError(f"relay_url must start with http:// or https://, got: {relay_url!r}")
        return url + "/ws"

    async def _connect_and_register(self, tools: list[ToolInfo], servers: list[ServerConsoles] | None = None) -> None:
        """Connect to the relay WebSocket and send registration message.

        Sets self._ws and self._location_id on success.
        Raises ConnectionError if registration fails.
        """
        ws = await websockets.connect(
            self._ws_url,
            subprotocols=[websockets.Subprotocol("unifi-relay-v1")],
            additional_headers={
                "Authorization": f"Bearer {self._config.relay_token}",
                "User-Agent": "unifi-mcp-relay/1.0",
            },
        )

        # Send registration
        register_msg = RegisterMessage(
            token=self._config.relay_token,
            location_name=self._config.location_name,
            tools=tools,
            servers=list(servers or ()),
        )
        await ws.send(register_msg.to_json())

        # Wait for registration confirmation
        raw = await ws.recv()
        response = parse_message(raw)

        if not isinstance(response, RegisteredMessage):
            await ws.close()
            raise ConnectionError(f"Registration failed: expected RegisteredMessage, got {type(response).__name__}")

        self._ws = ws
        self._location_id = response.location_id
        logger.info(
            "[client] Registered at relay as location '%s' (id=%s)",
            response.location_name,
            response.location_id,
        )

    async def _handle_message(self, msg: object | None, ws: object) -> None:
        """Dispatch an inbound message to the appropriate handler."""
        if msg is None:
            return

        if isinstance(msg, HeartbeatMessage):
            ack = HeartbeatAckMessage()
            await ws.send(ack.to_json())
        elif isinstance(msg, ToolCallMessage):
            # Spawn as a task so multiple calls run concurrently; hold a reference
            # to prevent GC and observe errors via the done callback.
            task = asyncio.create_task(self._handle_tool_call(msg, ws))
            self._pending_tasks.add(task)
            task.add_done_callback(self._pending_tasks.discard)
        elif isinstance(msg, ResourceReadMessage):
            task = asyncio.create_task(self._handle_resource_read(msg, ws))
            self._pending_tasks.add(task)
            task.add_done_callback(self._pending_tasks.discard)
        elif isinstance(msg, ErrorMessage):
            logger.warning("[client] Error from relay: %s (code=%s)", msg.message, msg.code)
        else:
            logger.debug("[client] Unhandled message type: %s", type(msg).__name__)

    async def _handle_tool_call(self, msg: ToolCallMessage, ws: object) -> None:
        """Handle a single tool call, invoking the handler and sending the result."""
        if self._tool_call_handler is None:
            error_result = ToolResultMessage(call_id=msg.call_id, error="No tool call handler configured")
            await ws.send(error_result.to_json())
            return

        try:
            timeout = msg.timeout_ms / 1000 if msg.timeout_ms > 0 else None
            # A call the worker routed to one server carries it; older workers name none.
            call = (
                self._tool_call_handler(msg.tool_name, msg.arguments)
                if msg.server is None
                else self._tool_call_handler(msg.tool_name, msg.arguments, server=msg.server)
            )
            result, error = await asyncio.wait_for(call, timeout=timeout)
            if error is not None:
                response = ToolResultMessage(call_id=msg.call_id, error=error)
            else:
                response = ToolResultMessage(call_id=msg.call_id, result=result)
        except asyncio.TimeoutError:
            logger.warning("[client] Tool call '%s' timed out after %dms", msg.tool_name, msg.timeout_ms)
            response = ToolResultMessage(call_id=msg.call_id, error=f"Tool call timed out after {msg.timeout_ms}ms")
        except Exception as exc:
            logger.error("[client] Tool call handler raised for '%s': %s", msg.tool_name, exc, exc_info=True)
            response = ToolResultMessage(call_id=msg.call_id, error=str(exc))

        try:
            await ws.send(response.to_json())
        except Exception as exc:
            logger.error("[client] Failed to send tool result for call_id=%s: %s", msg.call_id, exc)

    async def _handle_resource_read(self, msg: ResourceReadMessage, ws: object) -> None:
        """Read one resource for the worker and send the result. The URI is never logged."""
        if self._resource_read_handler is None:
            response = ResourceResultMessage(call_id=msg.call_id, error="This relay serves no resources")
        else:
            try:
                timeout = msg.timeout_ms / 1000 if msg.timeout_ms > 0 else None
                result, error = await asyncio.wait_for(
                    self._resource_read_handler(msg.uri, msg.server), timeout=timeout
                )
                response = ResourceResultMessage(call_id=msg.call_id, result=result, error=error)
            except asyncio.TimeoutError:
                logger.warning("[client] Resource read on %s timed out after %dms", msg.server, msg.timeout_ms)
                response = ResourceResultMessage(
                    call_id=msg.call_id, error=f"Resource read timed out after {msg.timeout_ms}ms"
                )
            except Exception as exc:
                logger.error("[client] Resource read handler raised: %s", type(exc).__name__)
                response = ResourceResultMessage(call_id=msg.call_id, error=type(exc).__name__)

        try:
            await ws.send(response.to_json())
        except Exception as exc:
            logger.error("[client] Failed to send resource result for call_id=%s: %s", msg.call_id, exc)

    async def _message_loop(self, ws: object) -> None:
        """Read and dispatch messages until the connection closes."""
        async for raw in ws:
            msg = parse_message(raw)
            await self._handle_message(msg, ws)

    async def run(
        self,
        tools: list[ToolInfo],
        tool_call_handler: ToolCallHandler,
        *,
        catalog_provider: Callable[[], list[ToolInfo]] | None = None,
        servers_provider: Callable[[], list[ServerConsoles]] | None = None,
        resource_read_handler: ResourceReadHandler | None = None,
    ) -> None:
        """Main loop: connect, register, handle messages, reconnect on failure.

        Reconnects with exponential backoff. Stops on auth failures (close codes 4001/4003
        or 'rejected'/'auth' in error messages). When provided, ``catalog_provider``
        supplies the latest discovered catalog for every reconnect registration, and
        ``servers_provider`` the local servers with the consoles each serves.
        ``resource_read_handler`` reads a resource the worker routed to one server.
        """
        self._tool_call_handler = tool_call_handler
        self._resource_read_handler = resource_read_handler
        self._running = True
        backoff = 1.0
        self._report("connecting")

        while self._running:
            state = "offline"
            try:
                registration_tools = catalog_provider() if catalog_provider is not None else tools
                registration_servers = servers_provider() if servers_provider is not None else []
                await self._connect_and_register(registration_tools, registration_servers)
                backoff = 1.0  # Reset on successful connection
                logger.info("[client] Connected and registered, entering message loop")
                self._report("connected")
                await self._message_loop(self._ws)
            except websockets.ConnectionClosed as exc:
                close_code = exc.rcvd.code if exc.rcvd else None
                close_reason = exc.rcvd.reason if exc.rcvd else ""
                if self._is_auth_failure(exc):
                    logger.error(
                        "[client] Authentication failure (code=%s, reason=%s). Stopping.",
                        close_code,
                        close_reason,
                    )
                    self._running = False
                    self._report("refused")
                    break
                logger.warning(
                    "[client] Connection closed (code=%s, reason=%s). Reconnecting in %.1fs...",
                    close_code,
                    close_reason,
                    backoff,
                )
            except ConnectionError as exc:
                error_str = str(exc).lower()
                if "rejected" in error_str or "auth" in error_str:
                    logger.error("[client] Auth-related connection error: %s. Stopping.", exc)
                    self._running = False
                    self._report("refused")
                    break
                logger.warning("[client] Connection error: %s. Reconnecting in %.1fs...", exc, backoff)
            except OSError as exc:
                # No internet, no such name, no route: ordinary for a home, and retried.
                logger.warning("[client] Cannot reach the relay: %s. Reconnecting in %.1fs...", exc, backoff)
            except websockets.InvalidStatus as exc:
                status = exc.response.status_code
                if status in (401, 403):
                    state = "refused"
                logger.error("[client] The relay answered HTTP %s. Reconnecting in %.1fs...", status, backoff)
            except Exception as exc:
                logger.error("[client] Unexpected error: %s. Reconnecting in %.1fs...", exc, backoff, exc_info=True)

            if self._running:
                self._report(state)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, self._config.reconnect_max_delay)

        self._ws = None
        logger.info("[client] Run loop ended")

    @staticmethod
    def _is_auth_failure(exc: websockets.ConnectionClosed) -> bool:
        """Check if a connection close indicates an authentication failure."""
        close_code = exc.rcvd.code if exc.rcvd else None
        close_reason = exc.rcvd.reason if exc.rcvd else ""
        if close_code in _AUTH_FAILURE_CODES:
            return True
        reason = (close_reason or "").lower()
        if "rejected" in reason or "auth" in reason:
            return True
        return False

    async def send_catalog_update(self, tools: list[ToolInfo], servers: list[ServerConsoles] | None = None) -> bool:
        """Send a catalog update over the active WebSocket.

        Returns True if sent successfully, False if not connected.
        """
        ws = self._ws
        if ws is None or not hasattr(ws, "state") or ws.state != WsState.OPEN:
            return False

        msg = CatalogUpdateMessage(tools=tools, servers=list(servers or ()))
        try:
            await ws.send(msg.to_json())
        except Exception as exc:
            logger.warning("[client] Failed to send catalog update: %s", exc)
            return False
        logger.info("[client] Sent catalog update with %d tools", len(tools))
        return True

    async def stop(self) -> None:
        """Graceful shutdown: stop the run loop and close the WebSocket."""
        self._running = False
        # Cancel any pending tool call tasks
        for task in list(self._pending_tasks):
            task.cancel()
        self._pending_tasks.clear()
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception as exc:
                logger.debug("[client] Error closing WebSocket: %s", exc)
            self._ws = None
