"""Shared tool registration mode dispatch for MCP servers.

All three MCP servers (Network, Protect, Access) use the same three-mode
registration pattern: ``meta_only``, ``lazy``, and ``eager``.  This module
extracts that dispatch logic so each server's ``main.py`` only needs to
call :func:`register_tools_for_mode` with server-specific parameters.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Sequence

from unifi_mcp_shared.tool_index import normalize_tool_annotations
from unifi_mcp_shared.vault_list import register_vault_list, vault_list_name, vault_list_offered


def _parse_filter_list(value: Any) -> list[str] | None:
    """Parse a comma-separated string (or None/null) into a list or None."""
    if isinstance(value, str) and value not in ("null", ""):
        return [item.strip() for item in value.split(",")]
    if value in (None, "null", ""):
        return None
    # Already a list or other type — pass through
    return value


def _read_only(tool: Any) -> bool:
    return (normalize_tool_annotations(getattr(tool, "annotations", None)) or {}).get("readOnlyHint") is True


async def register_lazy_direct_tools(server: Any, lazy_loader: Any, tool_names: Sequence[str]) -> None:
    """List read-only domain tools directly in lazy mode.

    Lazy mode lists only meta-tools, and its one route to a domain tool,
    ``*_execute``, is not read-only, so a client that permits only
    ``readOnlyHint`` tools reaches no domain tool at all. Registering these
    tools at startup lists them with their own annotations.

    Only the named tools register: the other tools in their modules are held
    by the loader and register when first loaded, so ``*_execute`` reaches
    them as before. Every named tool must be read-only, and nothing else may
    register; anything else fails startup rather than widening what lazy mode
    exposes.
    """
    before = {tool.name for tool in await server.list_tools()}
    failed = await lazy_loader.load_only(tool_names)
    if failed:
        raise ValueError(f"lazy direct tool {failed[0]!r} could not be loaded")
    tools = {tool.name: tool for tool in await server.list_tools()}
    problems = [f"{name} is not registered" for name in tool_names if name not in tools]
    problems += [f"{name} is not read-only" for name in tool_names if name in tools and not _read_only(tools[name])]
    problems += [f"{name} was registered alongside them" for name in sorted(set(tools) - before - set(tool_names))]
    if problems:
        raise ValueError("lazy direct tools must be read-only and registered alone: " + "; ".join(problems))


async def register_tools_for_mode(
    *,
    mode: str,
    server: Any,
    original_tool_decorator: Callable,
    tool_index_handler: Callable,
    start_async_tool: Callable,
    get_job_status: Callable,
    register_tool: Callable,
    tool_module_map: dict,
    setup_lazy_loading: Callable,
    base_package: str,
    config: Any,
    logger: logging.Logger,
    support_bundle_handler: Callable | None = None,
    support_bundle_per_console: bool = False,
    prefix: str = "",
    server_label: str = "",
    register_meta_tools: Callable | None = None,
    register_load_tools: Callable | None = None,
    auto_load_tools: Callable | None = None,
    include_meta_tools: bool = True,
    lazy_direct_tools: Sequence[str] = (),
    cancel_job: Callable | None = None,
) -> None:
    """Register meta-tools and domain tools based on *mode*.

    Args:
        mode: One of ``"meta_only"``, ``"lazy"``, or ``"eager"``.
        server: The FastMCP server instance.
        original_tool_decorator: The unwrapped ``server.tool`` decorator.
        tool_index_handler: Handler for the tool index meta-tool.
        start_async_tool: Handler for starting async tool execution.
        get_job_status: Handler for checking async job status.
        register_tool: Function to register tool metadata in the index.
        tool_module_map: Mapping of tool names to their module paths.
        setup_lazy_loading: Function to set up lazy loading for the server.
        base_package: Dotted package path for tool modules (e.g. ``"unifi_network_mcp.tools"``).
        config: Server config object (used for ``enabled_categories``/``enabled_tools``).
        logger: Logger instance.
        support_bundle_handler: Optional runtime callback; legacy callers can omit it.
        support_bundle_per_console: The handler reports on the console each call
            targets (see :func:`unifi_mcp_shared.meta_tools.register_meta_tools`).
        prefix: Tool name prefix (e.g. ``"protect"``). Empty string for Network (uses ``"unifi"``).
        server_label: Human-readable server name (e.g. ``"UniFi Protect"``).
        register_meta_tools: Shared meta-tools registration function.
        register_load_tools: Shared load_tools registration function.
        auto_load_tools: Shared eager tool auto-discovery function.
        include_meta_tools: Whether to expose indirect discovery, execute, and
            batch tools. Disabling is supported only in eager mode, where
            direct tools can be allowlisted independently.
        lazy_direct_tools: Read-only tools lazy mode lists directly at startup
            (see :func:`register_lazy_direct_tools`). Ignored in other modes:
            eager lists every tool and meta_only lists none.
        cancel_job: Handler that cancels a queued job, for ``*_batch_cancel``
            (``unifi_core.jobs.cancel_job`` when omitted).
    """
    if not include_meta_tools and mode != "eager":
        raise ValueError("meta-tools can be disabled only in eager registration mode")

    enabled_categories = _parse_filter_list(config.server.get("enabled_categories")) if mode == "eager" else None
    enabled_tools = _parse_filter_list(config.server.get("enabled_tools")) if mode == "eager" else None
    if not include_meta_tools and not (enabled_categories or enabled_tools):
        raise ValueError("disabling meta-tools requires enabled_categories or enabled_tools")

    # Late-import defaults from shared package if not provided
    if include_meta_tools and register_meta_tools is None:
        from unifi_mcp_shared.meta_tools import register_meta_tools
    if register_load_tools is None:
        from unifi_mcp_shared.meta_tools import register_load_tools
    if auto_load_tools is None:
        from unifi_mcp_shared.tool_loader import auto_load_tools

    # Build kwargs for meta-tools (prefix/server_label only if non-default)
    meta_kwargs: dict[str, Any] = dict(
        server=server,
        tool_decorator=original_tool_decorator,
        tool_index_handler=tool_index_handler,
        start_async_tool=start_async_tool,
        get_job_status=get_job_status,
        register_tool=register_tool,
    )
    if support_bundle_handler is not None:
        meta_kwargs["support_bundle_handler"] = support_bundle_handler
        if support_bundle_per_console:
            meta_kwargs["support_bundle_per_console"] = True
    if cancel_job is not None:
        meta_kwargs["cancel_job"] = cancel_job
    if prefix:
        meta_kwargs["prefix"] = prefix
        meta_kwargs["server_label"] = server_label

    tool_prefix = prefix or "unifi"
    run_tools = ", ".join(f"{tool_prefix}_{effect}" for effect in ("read", "change", "disrupt"))
    if include_meta_tools:
        from unifi_mcp_shared.tool_index import load_package_manifest

        if load_package_manifest(base_package) == {"read"}:
            meta_kwargs["effects"] = ("read",)
            run_tools = f"{tool_prefix}_read"
        register_meta_tools(**meta_kwargs)
        if vault_list_offered(config.server):
            register_vault_list(original_tool_decorator, tool_prefix)
            server.accept_unmanifested(vault_list_name(tool_prefix))
    else:
        logger.info("Meta-tools disabled for confined eager registration")

    support_hint = f", {tool_prefix}_get_support_bundle" if support_bundle_handler is not None else ""

    if mode == "meta_only":
        logger.info("Tool registration mode: meta_only")
        logger.info("   Meta-tools: %s_tool_index, %s%s", tool_prefix, run_tools, support_hint)
        logger.info("   Use %s to run domain tools by name", run_tools)
        logger.info("   To load all tools directly: set UNIFI_TOOL_REGISTRATION_MODE=eager")

        setup_lazy_loading(server, original_tool_decorator)
        logger.info("   On-demand loader ready - %d tools available by name", len(tool_module_map))

    elif mode == "lazy":
        logger.info("Tool registration mode: lazy")
        logger.info(
            "   Meta-tools: %s_tool_index, %s, %s_load_tools%s", tool_prefix, run_tools, tool_prefix, support_hint
        )
        logger.info("   Use %s to run any tool - they work with all clients", run_tools)

        lazy_loader = setup_lazy_loading(server, original_tool_decorator)

        load_kwargs: dict[str, Any] = dict(
            server=server,
            tool_decorator=original_tool_decorator,
            lazy_loader=lazy_loader,
            register_tool=register_tool,
            tool_module_map=tool_module_map,
        )
        if prefix:
            load_kwargs["prefix"] = prefix
            load_kwargs["server_label"] = server_label
        register_load_tools(**load_kwargs)

        if lazy_direct_tools:
            await register_lazy_direct_tools(server, lazy_loader, lazy_direct_tools)
            logger.info("   Read-only tools listed directly: %s", ", ".join(lazy_direct_tools))

        logger.info("   Lazy loader ready - %d tools available on-demand", len(tool_module_map))

    else:  # eager
        logger.info("Tool registration mode: eager")

        if enabled_categories:
            logger.info("   Filtering by categories: %s", enabled_categories)
        elif enabled_tools:
            logger.info("   Filtering to %d specific tools", len(enabled_tools))
        else:
            logger.info("   All tools registered (no filtering)")

        filtering = auto_load_tools(
            base_package=base_package,
            enabled_categories=enabled_categories,
            enabled_tools=enabled_tools,
            server=server,
        )
        if filtering is not None:
            await filtering

    # Log registered tools
    try:
        tools = await server.list_tools()
        logger.debug("Registered tools: %s", [tool.name for tool in tools])
    except Exception as e:
        logger.debug("Error listing tools: %s", e)
