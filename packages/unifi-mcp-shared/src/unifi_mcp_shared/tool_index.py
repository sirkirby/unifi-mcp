"""Tool index and registry system for MCP servers.

This module provides a registry to capture metadata about all registered tools,
enabling code-execution mode and programmatic tool discovery.

The registry is populated during tool registration via the permissioned_tool
decorator, and can be queried via the server's tool_index tool.

In lazy mode, tool metadata is read from a static manifest (tools_manifest.json)
generated at build time, allowing full tool discovery without runtime imports.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict

from unifi_core.policy_gate import DESTRUCTIVE_GATE_ACTION, RISK_ERASES_DATA
from unifi_core.targeting import TargetRefused, operation_for

from unifi_mcp_shared.console_targeting import (
    active_console_registry,
    add_console_property,
    multi_console,
    published_consoles,
    targeted_operation,
)
from unifi_mcp_shared.effect_limit import LIMIT_MEANING, OVER_LIMIT, effect_limit, within_limit
from unifi_mcp_shared.preview_token import add_preview_token_property, preview_token_mode_enabled, takes_preview_token
from unifi_mcp_shared.tool_effect import ToolEffect, tool_effect

logger = logging.getLogger(__name__)

_MANIFEST_CACHE: Dict[Path, Dict[str, Any]] = {}
_ANNOTATION_FIELDS = ("title", "readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")

# ---------------------------------------------------------------------------
# Tool metadata structure
# ---------------------------------------------------------------------------


@dataclass
class ToolMetadata:
    """Metadata about a registered MCP tool.

    Attributes:
        name: Tool name (e.g., "unifi_list_clients")
        title: Human-readable display title for clients
        description: Human-readable description of what the tool does
        input_schema: JSON Schema describing the tool's input parameters
        output_schema: Optional JSON Schema describing the tool's output structure
        auth_method: Credential requirement -- local_only, api_key_only, either, or both.
        annotations: MCP ToolAnnotations (readOnlyHint, destructiveHint, idempotentHint, openWorldHint)
        risk: Declared risk class of a tool that can change state (erases_data, reachability or none)
        destructive_gate: Env vars of the category's destructive gate, most specific first: they enable an
            erases_data tool, or the inputs a routine tool refuses while the gate is closed
    """

    name: str
    description: str
    title: str | None = None
    input_schema: Dict[str, Any] = field(default_factory=dict)
    output_schema: Dict[str, Any] | None = None
    auth_method: str = "local_only"
    annotations: Dict[str, Any] | None = None  # MCP ToolAnnotations (readOnlyHint, destructiveHint, etc.)
    permission_category: str | None = None  # Permission category (e.g., "networks", "devices")
    permission_action: str | None = None  # Permission action (e.g., "create", "update", "delete")
    risk: str | None = None  # Risk class (erases_data, reachability, none)
    destructive_gate: list[str] | None = None  # Destructive gate env vars (erases_data tool or gated inputs)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary, excluding None values."""
        data = asdict(self)
        return {k: v for k, v in data.items() if v is not None}


# ---------------------------------------------------------------------------
# Global tool registry
# ---------------------------------------------------------------------------

# Global dictionary mapping tool names to their metadata
TOOL_REGISTRY: Dict[str, ToolMetadata] = {}

_TOKEN_PATTERN = re.compile(r"[a-z0-9]+")
_MAX_SEARCH_RESULTS = 20
_SEARCH_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "with",
    }
)


def normalize_tool_annotations(annotations: Any | None) -> Dict[str, Any] | None:
    """Copy declared MCP ToolAnnotations into a JSON-compatible registry value."""
    if annotations is None:
        return None

    if isinstance(annotations, dict):
        source = annotations
    elif hasattr(annotations, "model_dump"):
        source = annotations.model_dump(by_alias=True, exclude_none=True, exclude_unset=True)
    else:
        source = {field_name: getattr(annotations, field_name, None) for field_name in _ANNOTATION_FIELDS}
    normalized = {
        field_name: source[field_name]
        for field_name in _ANNOTATION_FIELDS
        if field_name in source and source[field_name] is not None
    }
    return normalized or None


def _tokenize(value: str) -> tuple[str, ...]:
    return tuple(_TOKEN_PATTERN.findall(value.lower()))


def _token_matches(query: str, candidate: str) -> bool:
    return candidate == query or (len(query) >= 4 and candidate.startswith(query))


def _contains_exact_phrase(tokens: tuple[str, ...], query_tokens: tuple[str, ...]) -> bool:
    phrase_length = len(query_tokens)
    return any(
        tokens[start : start + phrase_length] == query_tokens for start in range(len(tokens) - phrase_length + 1)
    )


def _rank_tools_by_search(tools: list[Dict[str, Any]], search: str) -> list[Dict[str, Any]]:
    query_tokens = tuple(
        dict.fromkeys(token for token in _tokenize(search) if len(token) >= 2 and token not in _SEARCH_STOP_WORDS)
    )
    if not query_tokens:
        return []

    required_matches = 1 if len(query_tokens) == 1 else max(2, (len(query_tokens) + 1) // 2)
    ranked: list[tuple[tuple[int, int, int], Dict[str, Any]]] = []

    for tool in tools:
        name_tokens = _tokenize(tool.get("name", ""))
        description_tokens = _tokenize(tool.get("description", ""))
        all_tokens = name_tokens + description_tokens

        matched_tokens = tuple(
            query_token
            for query_token in query_tokens
            if any(_token_matches(query_token, candidate) for candidate in all_tokens)
        )
        if len(matched_tokens) < required_matches:
            continue

        name_matches = sum(
            1 for query_token in query_tokens if any(_token_matches(query_token, c) for c in name_tokens)
        )
        exact_phrase = int(
            _contains_exact_phrase(name_tokens, query_tokens)
            or _contains_exact_phrase(description_tokens, query_tokens)
        )
        ranked.append(((exact_phrase, name_matches, len(matched_tokens)), tool))

    ranked.sort(key=lambda item: item[0], reverse=True)
    return [tool for _score, tool in ranked[:_MAX_SEARCH_RESULTS]]


def register_tool(
    name: str,
    description: str,
    title: str | None = None,
    input_schema: Dict[str, Any] | None = None,
    output_schema: Dict[str, Any] | None = None,
    auth_method: str = "local_only",
    annotations: Dict[str, Any] | None = None,
    permission_category: str | None = None,
    permission_action: str | None = None,
    risk: str | None = None,
    destructive_gate: list[str] | None = None,
) -> None:
    """Register a tool in the global registry.

    Args:
        name: Tool name
        description: Tool description
        title: Optional human-readable display title
        input_schema: JSON Schema for input parameters (defaults to empty object)
        output_schema: Optional JSON Schema for output structure
        auth_method: Credential requirement -- local_only, api_key_only, either, or both.
        annotations: MCP ToolAnnotations (readOnlyHint, destructiveHint, idempotentHint, openWorldHint)
        permission_category: Permission category (e.g., "networks", "devices")
        permission_action: Permission action (e.g., "create", "update", "delete")
        risk: Risk class the tool declared (erases_data, reachability or none)
        destructive_gate: Destructive gate env vars, most specific first (erases_data tool or gated inputs)
    """
    if input_schema is None:
        input_schema = {"type": "object", "properties": {}}

    metadata = ToolMetadata(
        name=name,
        description=description,
        title=title,
        input_schema=input_schema,
        output_schema=output_schema,
        auth_method=auth_method,
        annotations=annotations,
        permission_category=permission_category,
        permission_action=permission_action,
        risk=risk,
        destructive_gate=list(destructive_gate) if destructive_gate else None,
    )

    TOOL_REGISTRY[name] = metadata
    logger.debug("Registered tool in index: %s", name)


def get_tool_index(
    registration_mode: str = "lazy",
    manifest_path: Path | None = None,
    category: str | None = None,
    search: str | None = None,
    include_schemas: bool = False,
    name: str | None = None,
) -> Dict[str, Any]:
    """Get the tool index, optionally filtered to reduce response size.

    By default returns tool names and descriptions without full schemas
    (~38K chars for 169 tools vs ~127K with schemas).

    In lazy loading mode, reads tool metadata from a static manifest file
    (tools_manifest.json) generated at build time.

    Args:
        registration_mode: Current tool registration mode ("lazy", "eager", "meta_only").
        manifest_path: Path to the tools_manifest.json file for lazy mode.
        category: Filter to tools in this category (e.g. "clients", "firewall").
                  Derived from the last segment of the tool's module path.
        search: Case-insensitive token search ranked over tool name and description.
        include_schemas: If True, include full input/output schemas per tool.
        name: Exact, case-sensitive tool name. Cannot be combined with category or search.

    Returns:
        Dictionary with "tools", "count", and "categories" keys. A server that
        publishes its consoles (see
        :func:`~unifi_mcp_shared.console_targeting.published_consoles`) lists
        them under "consoles": handle, recorded identity and default site.
    """
    if name is not None and (category is not None or search is not None):
        return {"success": False, "error": "Tool index name cannot be combined with category or search."}
    module_map: Dict[str, str] = {}

    if registration_mode == "lazy" and manifest_path is not None:
        manifest = _load_manifest_cached(manifest_path)
        if manifest is not None:
            module_map = manifest.get("module_map", {})
            all_tools = manifest.get("tools", [])
            if preview_token_mode_enabled():
                all_tools = [_with_preview_token(tool) for tool in all_tools]
            if multi_console():
                all_tools = [_with_console(tool) for tool in all_tools]
        else:
            all_tools = _tools_from_registry()
    else:
        all_tools = _tools_from_registry()

    # Derive per-tool category from module_map (last segment of module path)
    def _category(tool_name: str) -> str:
        module = module_map.get(tool_name, "")
        return module.split(".")[-1] if module else ""

    # Build full category list before filtering
    all_categories = sorted({_category(t.get("name", "")) for t in all_tools} - {""})

    # Apply category filter
    if category:
        cat_lower = category.lower()
        all_tools = [t for t in all_tools if _category(t.get("name", "")).lower() == cat_lower]

    # Apply bounded token search over name + description.
    if search:
        all_tools = _rank_tools_by_search(all_tools, search)

    if name is not None:
        all_tools = [tool for tool in all_tools if tool.get("name") == name]

    # Strip schemas unless explicitly requested
    if not include_schemas:
        tools_out = [
            {
                "name": t["name"],
                **({"title": t["title"]} if t.get("title") else {}),
                "description": t.get("description", ""),
                "auth_method": t.get("auth_method", "local_only"),
                **({"risk": t["risk"]} if t.get("risk") else {}),
                **({"destructive_gate": t["destructive_gate"]} if t.get("destructive_gate") else {}),
                # Classification is not schema: every tier says whether a tool reads or writes.
                **({"permission_category": t["permission_category"]} if t.get("permission_category") else {}),
                **({"permission_action": t["permission_action"]} if t.get("permission_action") else {}),
                **_run_with(t),
            }
            for t in all_tools
        ]
    else:
        tools_out = [{**t, **_run_with(t)} for t in all_tools]

    result: Dict[str, Any] = {
        "tools": tools_out,
        "count": len(tools_out),
        "categories": all_categories,
    }
    if category or search or name is not None:
        result["filtered"] = True
    limit = effect_limit()
    if limit != "disrupt":
        result["limit"] = f"This server is set to {LIMIT_MEANING[limit]}. Tools marked over_limit are refused."
    consoles = published_consoles()
    if consoles is not None:
        result["consoles"] = consoles
    return result


def _run_with(tool: Dict[str, Any]) -> Dict[str, Any]:
    """Name the dispatcher that runs a domain tool; meta-tools declare no action and are called directly.

    A tool this server's limit refuses says so.
    """
    action = tool.get("permission_action")
    if not action:
        return {}
    prefix = str(tool["name"]).split("_", 1)[0]
    effect = tool_effect(tool.get("annotations"), action, tool.get("risk"))
    return {
        "run_with": f"{prefix}_{effect}",
        **({} if within_limit(effect, effect_limit()) else {OVER_LIMIT: True}),
    }


def load_package_manifest(base_package: str) -> frozenset[ToolEffect]:
    """Read the manifest a server ships, so its tools are known before any module or the index is loaded.

    Returns the effects its domain tools have; empty when it ships no manifest.
    """
    effects: set[ToolEffect] = set()
    package = importlib.util.find_spec(base_package.split(".", 1)[0])
    for location in (package.submodule_search_locations or []) if package else []:
        path = Path(location) / "tools_manifest.json"
        manifest = _load_manifest_cached(path) if path.is_file() else None
        for tool in (manifest or {}).get("tools") or []:
            if isinstance(tool, dict) and tool.get("permission_action"):
                effects.add(tool_effect(tool.get("annotations"), tool["permission_action"], tool.get("risk")))
    return frozenset(effects)


def registered_tool_effect(name: str) -> ToolEffect | None:
    """The effect of a tool this server has, loaded or not; None when it has no such tool."""
    meta = TOOL_REGISTRY.get(name)
    if meta is not None:
        return tool_effect(meta.annotations, meta.permission_action, meta.risk)
    for manifest in _MANIFEST_CACHE.values():
        for tool in manifest.get("tools") or []:
            if isinstance(tool, dict) and tool.get("name") == name:
                return tool_effect(tool.get("annotations"), tool.get("permission_action"), tool.get("risk"))
    return None


def _load_manifest_cached(manifest_path: Path) -> Dict[str, Any] | None:
    """Load and parse a tools manifest, caching the parsed result by path."""
    cached = _MANIFEST_CACHE.get(manifest_path)
    if cached is not None:
        return cached

    if not manifest_path.exists():
        logger.warning(
            "Tool manifest not found at %s. Run the manifest generation script to generate it.",
            manifest_path,
        )
        return None

    try:
        with open(manifest_path) as f:
            manifest = json.load(f)
    except Exception as e:
        logger.warning("Failed to load tool manifest: %s, falling back to runtime", e)
        return None
    if not isinstance(manifest, dict):
        logger.warning("Tool manifest at %s is not a JSON object, falling back to runtime", manifest_path)
        return None

    logger.debug("Loaded tool index from manifest: %d tools", manifest.get("count", 0))
    _MANIFEST_CACHE[manifest_path] = manifest
    return manifest


def policy_gates_from_manifest(manifest_path: Path) -> frozenset[tuple[str, str]]:
    """Return the ``(permission_category, permission_action)`` pairs a manifest's tools register.

    Categories are the manifest shorthand; resolve them through the server's
    category map (``PolicyGateChecker``) before building env var names.
    A category holding a tool of risk class ``erases_data``, or a routine tool
    whose dangerous inputs need the destructive gate (one that lists
    ``destructive_gate``), also yields a ``(category, "destructive")`` pair.
    A missing or unreadable manifest yields no gates.
    """
    manifest = _load_manifest_cached(manifest_path)
    if manifest is None:
        return frozenset()
    tools = manifest.get("tools")
    if not isinstance(tools, list):
        return frozenset()
    gates = set()
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        category = tool.get("permission_category")
        action = tool.get("permission_action")
        if isinstance(category, str) and isinstance(action, str) and category and action:
            gates.add((category, action))
            if tool.get("risk") == RISK_ERASES_DATA or tool.get("destructive_gate"):
                gates.add((category, DESTRUCTIVE_GATE_ACTION))
    return frozenset(gates)


def _with_preview_token(tool: Any) -> Any:
    """Add ``preview_token`` to a manifest entry's input schema when the tool takes one.

    The committed manifest is generated with preview tokens off, so in lazy mode
    the index has to apply the registration rule itself.
    """
    if not isinstance(tool, dict) or not isinstance(tool.get("schema"), dict):
        return tool
    input_schema = tool["schema"].get("input")
    properties = input_schema.get("properties") if isinstance(input_schema, dict) else None
    if not isinstance(properties, dict) or not takes_preview_token(tool.get("permission_action"), properties):
        return tool
    return {**tool, "schema": {**tool["schema"], "input": add_preview_token_property(input_schema)}}


def _with_console(tool: Any) -> Any:
    """Add the required ``console`` argument to a manifest entry, as registration does.

    The committed manifest is generated for one console. With more than one,
    every classified tool takes ``console``, and every write also takes the
    ``preview_token`` its confirmed call needs. Tools with no declared action
    (the meta-tools) are dispatchers and take no console of their own, except
    one registered to report on a console, such as the support bundle.
    """
    registry = active_console_registry()
    if registry is None or not isinstance(tool, dict) or not isinstance(tool.get("schema"), dict):
        return tool
    input_schema = tool["schema"].get("input")
    properties = input_schema.get("properties") if isinstance(input_schema, dict) else None
    if not isinstance(properties, dict):
        return tool
    # A meta-tool that reports on one console (the support bundle) is registered
    # as targeted with its own operation; domain tools carry theirs in the manifest.
    operation = targeted_operation(str(tool.get("name")))
    if operation is None:
        try:
            operation = operation_for(tool.get("permission_action"), tool.get("risk"))
        except TargetRefused:
            return tool
    if operation == "write" and "confirm" in properties:
        input_schema = add_preview_token_property(input_schema)
    return {**tool, "schema": {**tool["schema"], "input": add_console_property(input_schema, registry, operation)}}


def _tools_from_registry() -> list:
    """Build tool list from the runtime TOOL_REGISTRY (fallback for non-lazy mode)."""
    return [
        {
            "name": meta.name,
            **({"title": meta.title} if meta.title is not None else {}),
            "description": meta.description,
            "auth_method": meta.auth_method,
            "schema": {
                "input": meta.input_schema,
                **({"output": meta.output_schema} if meta.output_schema else {}),
            },
            **({"annotations": meta.annotations} if meta.annotations is not None else {}),
            **({"permission_category": meta.permission_category} if meta.permission_category is not None else {}),
            **({"permission_action": meta.permission_action} if meta.permission_action is not None else {}),
            **({"risk": meta.risk} if meta.risk is not None else {}),
            **({"destructive_gate": meta.destructive_gate} if meta.destructive_gate else {}),
        }
        for meta in TOOL_REGISTRY.values()
    ]


# ---------------------------------------------------------------------------
# MCP tool handler
# ---------------------------------------------------------------------------


async def tool_index_handler(args: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Default handler for the tool_index tool.

    Servers should wrap this or call get_tool_index() directly to pass
    their registration_mode and manifest_path.

    Accepts optional filter args:
        category (str): Filter by tool category (module suffix, e.g. "clients").
        search (str): Case-insensitive token search ranked over name/description.
        include_schemas (bool): Include full schemas per tool. Defaults to False.

    Returns:
        Dictionary containing matching tools with name, description,
        and (if include_schemas) full schemas.
    """
    args = args or {}
    return get_tool_index(
        name=args.get("name"),
        category=args.get("category"),
        search=args.get("search"),
        include_schemas=bool(args.get("include_schemas", False)),
    )
