# ruff: noqa: E402
"""Main entry-point for the UniFi-Protect MCP server.

Responsibilities:
- configure permissions wrappers
- start FastMCP (stdio) and connect to UniFi Protect in the background
"""

import asyncio
from contextlib import suppress
from functools import partial

from unifi_core.policy_gate import PolicyGateChecker
from unifi_mcp_shared.permissioned_tool import create_permissioned_tool
from unifi_protect_mcp.bootstrap import (
    UNIFI_TOOL_REGISTRATION_MODE,
    logger,
)  # ensures logging/env setup early
from unifi_protect_mcp.categories import (
    LAZY_DIRECT_TOOLS,
    PROTECT_CATEGORY_MAP,
    TOOL_MODULE_MAP,
    policy_gates,
    setup_lazy_loading,
)
from unifi_protect_mcp.jobs import get_job_status, start_async_tool
from unifi_protect_mcp.reconnect import reconnecting_tool_decorator

# Shared singletons
from unifi_protect_mcp.runtime import (
    config,
    connection_manager,
    console_handles,
    for_console,
    get_operation_gate,
    get_support_bundle_handler,
    server,
    serves_several_consoles,
)
from unifi_protect_mcp.tool_index import register_tool, tool_index_handler
from unifi_protect_mcp.utils.config_helpers import parse_config_bool
from unifi_protect_mcp.utils.diagnostics import diagnostics_enabled, wrap_tool

# --- Permission system setup (module-level, before any tool imports) ---

_original_tool_decorator = getattr(server, "_original_tool", server.tool)

# Domain tools take their turn at the controller's operation gate first (writes
# one at a time in request order, reads capped), then reconnect when the
# controller was unavailable at start-up. Meta-tools register with the plain
# decorator: discovery never contacts the controller and is never gated.
server.tool = create_permissioned_tool(
    original_tool_decorator=_original_tool_decorator,
    connection_decorator=lambda tool_decorator: reconnecting_tool_decorator(tool_decorator, connection_manager),
    gate_provider=get_operation_gate,
    policy_gate_checker=PolicyGateChecker(server_prefix="protect", category_map=PROTECT_CATEGORY_MAP),
    server_prefix="protect",
    register_tool_fn=register_tool,
    diagnostics_enabled_fn=diagnostics_enabled,
    wrap_tool_fn=wrap_tool,
    logger=logger,
)

logger.info("Loaded configuration globally.")
logger.info("Using global ProtectConnectionManager instance.")
logger.info("Using global Manager instances.")


def _protect(handle: str | None) -> str:
    """How logs name a console: by its handle with several, never by its address."""
    return "UniFi Protect" if handle is None else f"UniFi Protect console {handle!r}"


async def start_event_listener(handle: str | None = None) -> None:
    """Start one console's event websocket listener when it is enabled.

    Runs after every successful connect, at start-up or on an automatic
    reconnect, so real-time events resume as they would after a normal start.
    Each console's listener fills that console's own event buffer only.
    """
    ws_enabled_raw = config.protect.events.get("websocket_enabled", True) if hasattr(config, "protect") else True
    if not parse_config_bool(ws_enabled_raw):
        logger.info("Protect event websocket disabled via config.")
        return
    events = for_console(handle, "event_manager")
    try:
        events.set_server(server)
        await events.start_listening()
        if handle is None:
            logger.info("Protect event websocket listener started.")
        else:
            logger.info("Protect event websocket listener started for console %r.", handle)
    except Exception as ws_exc:
        if handle is None:
            logger.error(
                "Failed to start event websocket listener: %s. "
                "Real-time events will be unavailable; REST queries still work.",
                ws_exc,
                exc_info=True,
            )
        else:
            # The class only: transport errors can carry the console's address.
            logger.error(
                "Failed to start the event websocket listener for %s: %s. "
                "Its real-time events will be unavailable; REST queries still work.",
                _protect(handle),
                type(ws_exc).__name__,
            )


async def connect_at_startup(handle: str | None = None) -> bool:
    """Connect to one UniFi Protect console in the background while the server answers MCP requests.

    Domain tools wait for this connection within a bound. The event listener
    starts from the connect hook, here or on a later automatic reconnect.
    """
    connection = for_console(handle, "connection_manager")
    logger.info("Connecting to %s in the background...", _protect(handle))
    try:
        connected = await connection.initialize()
    except Exception as exc:
        # Nothing awaits this task's result; a failure must still be reported.
        logger.error("Unexpected error while connecting at startup: %s", type(exc).__name__)
        connected = False
    if not connected:
        logger.error(
            "Failed to connect to %s. Tools report the connection error and try to reconnect on later calls.",
            _protect(handle),
        )
        return False
    if handle is None:
        logger.info("Global Protect connection initialized successfully.")
    else:
        logger.info("Protect connection to console %r initialized successfully.", handle)
    return True


async def main_async():
    """Main asynchronous function to setup and run the server."""
    from unifi_core.policy_gate import check_deprecated_env_vars, check_unknown_policy_env_vars
    from unifi_mcp_shared.server_lifecycle import apply_log_level, install_asyncio_exception_handler
    from unifi_mcp_shared.setup_required import controller_host_configured, serve_setup_required
    from unifi_mcp_shared.tool_registration import register_tools_for_mode
    from unifi_mcp_shared.tracing import configure_tracing
    from unifi_mcp_shared.transport import resolve_http_auth_token, resolve_http_config, run_transports

    install_asyncio_exception_handler(logger)
    apply_log_level(config, "unifi-protect-mcp")
    configure_tracing("unifi-protect-mcp", logger=logger)
    check_deprecated_env_vars("protect", logger)
    check_unknown_policy_env_vars("protect", logger, policy_gates(), PROTECT_CATEGORY_MAP)
    if not controller_host_configured(config):
        # Answer initialize and explain setup instead of exiting; register no
        # controller tools and open no controller connection.
        await serve_setup_required(
            server=server,
            config=config,
            plugin_name="unifi-protect",
            env_prefix="PROTECT",
            tool_prefix="protect",
            default_port=3001,
            logger=logger,
        )
        return

    startup_tasks: list[asyncio.Task] = []
    try:
        # Answer initialize before reaching the controller: clients enforce a
        # short startup timeout. Each console connects on its own, and its event
        # listener starts after that connect, or after a later automatic reconnect.
        for handle in console_handles():
            for_console(handle, "connection_manager").add_connect_hook(
                start_event_listener if handle is None else partial(start_event_listener, handle)
            )
            startup_tasks.append(
                asyncio.create_task(
                    connect_at_startup() if handle is None else connect_at_startup(handle),
                    name="protect-startup-connect" if handle is None else f"protect-startup-connect-{handle}",
                )
            )

        # ---- Register MCP resources ----
        if serves_several_consoles():
            # A resource read names no console, so it could only serve one of
            # them; the tools that read the same data take ``console``.
            logger.info(
                "MCP resources are not offered with more than one console; use protect_recent_events and "
                "protect_get_snapshot with include_image=true."
            )
        else:
            try:
                import unifi_protect_mcp.resources.events  # noqa: F401
                import unifi_protect_mcp.resources.snapshots  # noqa: F401

                logger.info("MCP resources registered (events, snapshots).")
            except Exception as res_exc:
                logger.error("Failed to register MCP resources: %s", res_exc, exc_info=True)

        # ---- Register tools ----
        await register_tools_for_mode(
            mode=UNIFI_TOOL_REGISTRATION_MODE,
            server=server,
            original_tool_decorator=_original_tool_decorator,
            tool_index_handler=tool_index_handler,
            start_async_tool=start_async_tool,
            get_job_status=get_job_status,
            register_tool=register_tool,
            tool_module_map=TOOL_MODULE_MAP,
            setup_lazy_loading=setup_lazy_loading,
            base_package="unifi_protect_mcp.tools",
            config=config,
            logger=logger,
            support_bundle_handler=get_support_bundle_handler(),
            support_bundle_per_console=True,
            prefix="protect",
            server_label="UniFi Protect",
            lazy_direct_tools=LAZY_DIRECT_TOOLS,
        )

        # ---- Start transports ----
        http_enabled, http_transport, host, port = resolve_http_config(config.server, default_port=3001, logger=logger)
        await run_transports(
            server=server,
            http_enabled=http_enabled,
            host=host,
            port=port,
            http_transport=http_transport,
            logger=logger,
            env_prefix="PROTECT",
            auth_token=resolve_http_auth_token(
                env_prefix="PROTECT", logger=logger, configured=config.server.get("http", {}).get("auth_token")
            )
            if http_enabled
            else None,
        )
    finally:
        for task in startup_tasks:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        # Every console is cleaned up even when another's shutdown fails or the
        # shutdown is cancelled; a cancellation is re-raised once all steps ran.
        cancelled: asyncio.CancelledError | None = None
        for handle in console_handles():
            for name, step in (("event_manager", "stop_listening"), ("connection_manager", "close")):
                try:
                    await getattr(for_console(handle, name), step)()
                except asyncio.CancelledError as error:
                    cancelled = cancelled or error
                except Exception as error:
                    logger.error("Shutdown step %s.%s failed: %s", name, step, type(error).__name__)
        if cancelled is not None:
            raise cancelled


def main():
    """Synchronous entry point."""
    from unifi_mcp_shared.server_lifecycle import run_main

    run_main(main_async, logger=logger)


from unifi_mcp_shared.server_lifecycle import register_main_module

register_main_module("unifi_protect_mcp.main")

if __name__ == "__main__":
    main()
