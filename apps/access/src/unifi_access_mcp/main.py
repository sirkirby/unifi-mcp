# ruff: noqa: E402
"""Main entry-point for the UniFi-Access MCP server.

Responsibilities:
- configure permissions wrappers
- start FastMCP (stdio) and connect to UniFi Access in the background
"""

import asyncio
from contextlib import suppress
from functools import partial

from unifi_access_mcp.bootstrap import (
    UNIFI_TOOL_REGISTRATION_MODE,
    logger,
)  # ensures logging/env setup early
from unifi_access_mcp.categories import ACCESS_CATEGORY_MAP, TOOL_MODULE_MAP, policy_gates, setup_lazy_loading
from unifi_access_mcp.jobs import get_job_status, start_async_tool

# Shared singletons
from unifi_access_mcp.runtime import (
    config,
    connection_manager,  # noqa: F401  # the shared startup test harnesses patch it on this module
    console_handles,
    for_console,
    get_operation_gate,
    get_support_bundle_handler,
    server,
)
from unifi_access_mcp.tool_index import register_tool, tool_index_handler
from unifi_access_mcp.utils.config_helpers import parse_config_bool
from unifi_access_mcp.utils.diagnostics import diagnostics_enabled, wrap_tool
from unifi_mcp_shared.permissioned_tool import setup_permissioned_tool

# --- Permission system setup (module-level, before any tool imports) ---

_original_tool_decorator = getattr(server, "_original_tool", server.tool)

setup_permissioned_tool(
    server=server,
    category_map=ACCESS_CATEGORY_MAP,
    server_prefix="access",
    register_tool_fn=register_tool,
    diagnostics_enabled_fn=diagnostics_enabled,
    wrap_tool_fn=wrap_tool,
    logger=logger,
    # Writes one at a time in request order, reads capped, per controller.
    gate_provider=get_operation_gate,
)

logger.debug("Access MCP server module loaded; singletons initialised.")


def _access(handle: str | None) -> str:
    """How logs name a console: by its handle with several, never by its address."""
    return "UniFi Access" if handle is None else f"UniFi Access console {handle!r}"


async def _start_event_listener(handle: str | None = None) -> None:
    """Start one console's websocket event listener when enabled and connected.

    Each console's listener fills that console's own event buffer only.
    """
    ws_enabled_raw = config.access.events.get("websocket_enabled", True) if hasattr(config, "access") else True
    if not parse_config_bool(ws_enabled_raw):
        logger.info("Access event websocket disabled via config.")
        return
    events = for_console(handle, "event_manager")
    try:
        events.set_server(server)
        # start_listening needs an API client: the Access websocket is
        # key-authenticated, and a proxy-only session cannot open it.
        # It logs that condition itself and returns without raising, so
        # a proxy-only deployment keeps working with REST queries and
        # an empty recent-events buffer.
        await events.start_listening()
    except Exception as ws_exc:
        if handle is None:
            logger.error(
                "Failed to start event websocket listener: %s. Real-time events will be unavailable; REST queries still work.",
                ws_exc,
                exc_info=True,
            )
        else:
            # The class only: transport errors can carry the console's address.
            logger.error(
                "Failed to start the event websocket listener for %s: %s. "
                "Its real-time events will be unavailable; REST queries still work.",
                _access(handle),
                type(ws_exc).__name__,
            )


async def connect_at_startup(handle: str | None = None) -> bool:
    """Connect to one UniFi Access console in the background while the server answers MCP requests.

    Manager operations wait for this connection within a bound.
    """
    connection = for_console(handle, "connection_manager")
    logger.info("Connecting to %s in the background...", _access(handle))
    try:
        connected = await connection.initialize()
    except Exception as exc:
        # Nothing awaits this task's result; a failure must still be reported.
        logger.error("Unexpected error while connecting at startup: %s", type(exc).__name__)
        connected = False
    if not connected:
        logger.error(
            "Failed to connect to %s. Tools report the connection error and try to reconnect on later calls.",
            _access(handle),
        )
        return False
    if handle is None:
        logger.info("Global Access connection initialized successfully.")
        await _start_event_listener()
    else:
        logger.info("Access connection to console %r initialized successfully.", handle)
        await _start_event_listener(handle)
    return True


async def main_async():
    """Main asynchronous function to setup and run the server."""
    from unifi_core.policy_gate import check_deprecated_env_vars, check_unknown_policy_env_vars
    from unifi_mcp_shared.bootstrap import connects_on_demand
    from unifi_mcp_shared.server_lifecycle import apply_log_level, install_asyncio_exception_handler
    from unifi_mcp_shared.setup_required import controller_host_configured, serve_setup_required
    from unifi_mcp_shared.tool_registration import register_tools_for_mode
    from unifi_mcp_shared.tracing import configure_tracing
    from unifi_mcp_shared.transport import resolve_http_auth_token, resolve_http_config, run_transports

    install_asyncio_exception_handler(logger)
    apply_log_level(config, "unifi-access-mcp")
    configure_tracing("unifi-access-mcp", logger=logger)
    check_deprecated_env_vars("access", logger)
    check_unknown_policy_env_vars("access", logger, policy_gates(), ACCESS_CATEGORY_MAP)
    if not controller_host_configured(config):
        # Answer initialize and explain setup instead of exiting; register no
        # controller tools and open no controller connection.
        await serve_setup_required(
            server=server,
            config=config,
            plugin_name="unifi-access",
            env_prefix="ACCESS",
            tool_prefix="access",
            default_port=3002,
            logger=logger,
        )
        return

    startup_tasks: list[asyncio.Task] = []
    try:
        # Each console connects on its own. A console that was down at startup
        # is reconnected on demand by its managers; start its listener then, as
        # a successful startup would. Answer initialize before reaching any
        # controller: clients enforce a short startup timeout.
        on_demand = connects_on_demand(config)
        if on_demand:
            logger.info("Deferring controller initialization until the first tool call")
        for handle in console_handles():
            connection = for_console(handle, "connection_manager")
            connection.add_reconnect_callback(
                _start_event_listener if handle is None else partial(_start_event_listener, handle)
            )
            if on_demand:
                connection.connect_on_demand()
                continue
            startup_tasks.append(
                asyncio.create_task(
                    connect_at_startup() if handle is None else connect_at_startup(handle),
                    name="access-startup-connect" if handle is None else f"access-startup-connect-{handle}",
                )
            )

        # ---- Register MCP resources ----
        # With more than one console each resource URI names its console.
        try:
            import unifi_access_mcp.resources.events  # noqa: F401

            logger.info("MCP resources registered (events).")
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
            base_package="unifi_access_mcp.tools",
            config=config,
            logger=logger,
            support_bundle_handler=get_support_bundle_handler(),
            support_bundle_per_console=True,
            prefix="access",
            server_label="UniFi Access",
        )

        # ---- Start transports ----
        http_enabled, http_transport, host, port = resolve_http_config(config.server, default_port=3002, logger=logger)
        await run_transports(
            server=server,
            http_enabled=http_enabled,
            host=host,
            port=port,
            http_transport=http_transport,
            logger=logger,
            env_prefix="ACCESS",
            auth_token=resolve_http_auth_token(
                env_prefix="ACCESS", logger=logger, configured=config.server.get("http", {}).get("auth_token")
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
            try:
                await for_console(handle, "connection_manager").close()
            except asyncio.CancelledError as error:
                cancelled = cancelled or error
            except Exception as error:
                logger.error("Shutdown step connection_manager.close failed: %s", type(error).__name__)
        if cancelled is not None:
            raise cancelled


def main():
    """Synchronous entry point."""
    from unifi_mcp_shared.server_lifecycle import run_main

    run_main(main_async, logger=logger)


from unifi_mcp_shared.server_lifecycle import register_main_module

register_main_module("unifi_access_mcp.main")

if __name__ == "__main__":
    main()
