"""Forwards tool calls to the correct local MCP server."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from unifi_mcp_shared.meta_tools import is_meta_tool as _is_meta_tool

from unifi_mcp_relay.discovery import McpHttpClient, ServerInfo
from unifi_mcp_relay.policy import filter_relay_tools, filter_tool_index_result, relay_call_rejection

logger = logging.getLogger("unifi-mcp-relay")

_MAX_RELAY_BATCH_JOBS = 1_000
_RELAY_BATCH_STATUS_ERROR = "Batch status is available only for jobs started through this relay connection."
_RELAY_BATCH_CANCEL_ERROR = "Batch cancel is available only for jobs started through this relay connection."
# Job tools a caller may use only on jobs this relay started, and the error for each.
_RELAY_JOB_TOOL_ERRORS = {"_batch_status": _RELAY_BATCH_STATUS_ERROR, "_batch_cancel": _RELAY_BATCH_CANCEL_ERROR}

# Scope provenance to the backend URL as well as the product status tool.
type RelayBatchJobs = dict[tuple[str, str], dict[str, None]]


def _job_id_list(value: object) -> list[object] | None:
    """The jobIds a server would act on, or None when the relay cannot tell.

    The MCP server JSON-decodes a string sent for a list parameter, so a check
    that skipped strings would forward IDs it never inspected.
    """
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, list) else None


def _is_relay_meta_tool(name: str) -> bool:
    """Meta tools, including batch cancel on a shared package that predates it."""
    return _is_meta_tool(name) or name.endswith("_batch_cancel")


class ToolForwarder:
    """Routes tool calls to the correct local MCP server.

    Maintains persistent MCP HTTP clients per server URL with session ID tracking.
    The routing table maps tool names to server URLs derived from discovery results.
    """

    def __init__(
        self,
        server_infos: list[ServerInfo],
        *,
        batch_jobs: RelayBatchJobs | None = None,
        tokens: dict[str, str] | None = None,
    ) -> None:
        self._tool_to_url: dict[str, str] = {}
        # server key -> (url, tools it serves): a call that names its server runs only there.
        self._servers: dict[str, tuple[str, frozenset[str]]] = {}
        # Keys of the servers that serve MCP resources: a resource read goes to one of them only.
        self._resource_servers: set[str] = set()
        self._clients: dict[str, McpHttpClient] = {}
        self._lazy_load_tool_by_url: dict[str, str] = {}
        self._lazy_advertised_tools_by_url: dict[str, set[str]] = {}
        self._loaded_lazy_tools_by_url: dict[str, set[str]] = {}
        self._relay_batch_jobs: RelayBatchJobs = batch_jobs if batch_jobs is not None else {}
        self._in_flight = 0
        self._idle = asyncio.Event()
        self._idle.set()
        for info in server_infos:
            for tool in filter_relay_tools(info.tools):
                self._tool_to_url[tool.name] = info.url
            self._servers[info.server_key] = (info.url, frozenset(tool.name for tool in filter_relay_tools(info.tools)))
            if info.resources:
                self._resource_servers.add(info.server_key)
            if info.lazy_load_tool_name:
                self._lazy_load_tool_by_url[info.url] = info.lazy_load_tool_name
                self._lazy_advertised_tools_by_url[info.url] = {
                    tool.name for tool in info.tools if not _is_relay_meta_tool(tool.name)
                }
                self._loaded_lazy_tools_by_url.setdefault(info.url, set())
            if info.url not in self._clients:
                self._clients[info.url] = McpHttpClient(
                    info.url,
                    session_id=info.session_id,
                    protocol_version=info.protocol_version,
                    auth_token=(tokens or {}).get(info.url),
                )

    def get_server_url(self, tool_name: str, server: object = None) -> str | None:
        """Return the server URL responsible for the given tool, or None if unknown.

        With *server* (a key from registration) only that server is eligible,
        and only when it serves the tool: a call the worker routed to one
        console is never redirected to another server.
        """
        if relay_call_rejection(tool_name, {}) is not None:
            return None
        if server is None:
            return self._tool_to_url.get(tool_name)
        entry = self._servers.get(server) if isinstance(server, str) else None
        if entry is None or tool_name not in entry[1]:
            return None
        return entry[0]

    async def open(self) -> None:
        """Open HTTP sessions for all managed clients."""
        for client in self._clients.values():
            if hasattr(client, "open"):
                await client.open()

    async def close(self) -> None:
        """Close HTTP sessions for all managed clients.

        A call still running on them fails; wait for :meth:`wait_idle` first to let it finish.
        """
        for client in self._clients.values():
            await client.close()

    async def wait_idle(self) -> None:
        """Wait until no tool call or resource read is running."""
        await self._idle.wait()

    @contextmanager
    def _running_call(self) -> Iterator[None]:
        self._in_flight += 1
        self._idle.clear()
        try:
            yield
        finally:
            self._in_flight -= 1
            if not self._in_flight:
                self._idle.set()

    async def _call(self, server_url: str, tool_name: str, arguments: dict) -> Any:
        """Send a tools/call request to a specific server and parse the response.

        Args:
            server_url: The MCP server base URL.
            tool_name: The tool to invoke.
            arguments: Tool arguments dict.

        Returns:
        Parsed result: structuredContent when present, JSON-decoded text
        from content[0] if present, else raw result dict.

        Raises:
            RuntimeError: If no client is registered for the given server URL.
            Exception: Propagates any transport or protocol errors from the client.
        """
        client = self._clients.get(server_url)
        if not client:
            raise RuntimeError(f"No client for {server_url}")
        result = await client.request("tools/call", {"name": tool_name, "arguments": arguments})
        parsed = self._parse_tool_result(result, tool_name)
        return filter_tool_index_result(parsed) if tool_name.endswith("_tool_index") else parsed

    def _parse_tool_result(self, result: dict, tool_name: str) -> Any:
        """Parse a tools/call result from current or legacy MCP response shapes."""
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            return structured
        content = result.get("content", [])
        if content and content[0].get("type") == "text":
            raw_text = content[0].get("text", "")
            try:
                return json.loads(raw_text)
            except (json.JSONDecodeError, KeyError) as exc:
                logger.warning("[forwarder] Failed to parse tool response for %s: %s", tool_name, exc)
                return result
        return result

    async def _ensure_lazy_tool_loaded(self, server_url: str, tool_name: str) -> None:
        """Load a lazy-advertised tool on the backing server before forwarding."""
        load_tool_name = self._lazy_load_tool_by_url.get(server_url)
        if not load_tool_name:
            return
        if tool_name not in self._lazy_advertised_tools_by_url.get(server_url, set()):
            return
        loaded_tools = self._loaded_lazy_tools_by_url.setdefault(server_url, set())
        if tool_name in loaded_tools:
            return

        result = await self._call(server_url, load_tool_name, {"tools": [tool_name]})
        if isinstance(result, dict) and tool_name in result.get("loaded", []):
            loaded_tools.add(tool_name)
            return

        raise RuntimeError(f"Failed to load lazy tool {tool_name} via {load_tool_name}: {result}")

    async def forward(self, tool_name: str, arguments: dict, *, server: object = None) -> Any | None:
        """Forward a tool call to the correct server.

        Args:
            tool_name: The tool to invoke.
            arguments: Tool arguments dict.

        Returns:
            The tool result, or None if the tool is not known to any server.

        Raises:
            Exception: Propagates any transport or protocol errors from the client.
        """
        url = self.get_server_url(tool_name, server)
        if self._call_rejection(tool_name, arguments, url) is not None:
            return None
        if not url:
            logger.warning("[forwarder] Unknown tool: %s", tool_name)
            return None
        with self._running_call():
            await self._ensure_lazy_tool_loaded(url, tool_name)
            result = await self._call(url, tool_name, arguments)
        self._record_batch_jobs(tool_name, result, url)
        return result

    async def forward_with_error(self, tool_name: str, arguments: dict, *, server: object = None) -> Any | str:
        """Forward a tool call, returning an error string on any failure.

        Unlike ``forward()``, this method never raises. Unknown tools and
        transport errors both result in a descriptive error string.

        Args:
            tool_name: The tool to invoke.
            arguments: Tool arguments dict.
            server: The registered key of the server that must run it, or None.

        Returns:
            The tool result on success, or an error string on failure.
        """
        url = self.get_server_url(tool_name, server)
        rejection = self._call_rejection(tool_name, arguments, url)
        if rejection is not None:
            return rejection
        if not url:
            return f"Unknown tool: {tool_name}" if server is None else f"Unknown tool on that server: {tool_name}"
        try:
            with self._running_call():
                await self._ensure_lazy_tool_loaded(url, tool_name)
                result = await self._call(url, tool_name, arguments)
            self._record_batch_jobs(tool_name, result, url)
            return result
        except Exception as e:
            logger.exception("[forwarder] Failed to forward %s to %s", tool_name, url)
            return str(e)

    async def read_resource(self, uri: str, server: str) -> dict | str:
        """Read *uri* from the named server only; the server's result, or an error string.

        Never raises. The URI is the one the server serves (the worker has
        already named the console in it, or taken it out); it is not logged,
        since some URIs carry identifiers.
        """
        entry = self._servers.get(server)
        if entry is None or server not in self._resource_servers:
            return "That server serves no resources through this relay."
        client = self._clients.get(entry[0])
        if client is None:
            return "That server serves no resources through this relay."
        try:
            with self._running_call():
                result = await client.request("resources/read", {"uri": uri})
        except Exception as e:
            logger.warning("[forwarder] Resource read on %s failed: %s", server, type(e).__name__)
            return str(e) or type(e).__name__
        if not isinstance(result, dict) or not isinstance(result.get("contents"), list):
            return "The server answered a resource read without contents."
        return result

    def _call_rejection(self, tool_name: str, arguments: dict, url: str | None) -> str | None:
        rejection = relay_call_rejection(tool_name, arguments)
        if rejection is not None:
            return rejection
        suffix = next((suffix for suffix in _RELAY_JOB_TOOL_ERRORS if tool_name.endswith(suffix)), None)
        if suffix is None:
            return None

        job_ids: list[object] = []
        if arguments.get("jobId") is not None:
            job_ids.append(arguments["jobId"])
        if arguments.get("jobIds") is not None:
            listed = _job_id_list(arguments["jobIds"])
            if listed is None:
                return _RELAY_JOB_TOOL_ERRORS[suffix]
            job_ids.extend(listed)
        if not job_ids:
            return None

        # Jobs are recorded under the product's status tool; cancel shares that scope.
        status_name = f"{tool_name[: -len(suffix)]}_batch_status"
        known = self._relay_batch_jobs.get((url, status_name), {}) if url is not None else {}
        if any(not isinstance(job_id, str) or job_id not in known for job_id in job_ids):
            return _RELAY_JOB_TOOL_ERRORS[suffix]
        return None

    def _record_batch_jobs(self, tool_name: str, result: Any, url: str | None) -> None:
        if not tool_name.endswith("_batch") or not isinstance(result, dict):
            return
        jobs = result.get("jobs")
        if not isinstance(jobs, list):
            return

        status_name = f"{tool_name[: -len('_batch')]}_batch_status"
        if url is None:
            return
        known = self._relay_batch_jobs.setdefault((url, status_name), {})
        for job in jobs:
            if not isinstance(job, dict):
                continue
            job_id = job.get("jobId")
            if isinstance(job_id, str) and 0 < len(job_id) <= 128:
                known[job_id] = None
        while len(known) > _MAX_RELAY_BATCH_JOBS:
            del known[next(iter(known))]
