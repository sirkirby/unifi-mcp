"""Console targeting for MCP servers: one ``console`` argument, resolved before anything runs.

An MCP server configured with one console registers nothing from this module
and behaves exactly as before. With more than one console:

* every tool takes a required, keyword-only ``console`` argument. A write tool
  accepts one console handle. A read tool also accepts ``"*"`` (every console)
  or a list of handles;
* :func:`targeting_tool_decorator` is the outermost layer of every tool. It
  removes ``console`` from the call, resolves it with the core rules
  (:func:`unifi_core.targeting.resolve_targets`) and refuses before any other
  layer runs. Then it runs the rest of the tool once per target with
  :func:`current_target` set: the operation gate, the connection wait, the
  permission checks and the tool body all read the console from there;
* managers are reached through :func:`console_routed` handles, which resolve
  the current target's instance and raise when a call has none. A manager
  cannot be reached from outside a targeted call.

Every result carries a ``target`` label. A fan-out read returns one entry per
console under ``data.results``.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from typing import Any, Generic, Literal, TypeVar

from unifi_core.targeting import (
    FAN_OUT,
    ConsoleProfile,
    ConsoleRegistry,
    Operation,
    Target,
    TargetRefused,
    resolve_targets,
)

__all__ = [
    "CONSOLE_ARGUMENT",
    "ConsoleTargetMissing",
    "active_console_registry",
    "console_parameter_schema",
    "console_routed",
    "current_target",
    "multi_console",
    "published_consoles",
    "set_console_registry",
    "set_lone_console",
    "targeted",
    "targeted_operation",
    "targeted_tools",
    "targeting_tool_decorator",
]

CONSOLE_ARGUMENT = "console"

T = TypeVar("T")

logger = logging.getLogger(__name__)

_current_target: ContextVar[Target | None] = ContextVar("unifi_mcp_current_target", default=None)

# Tools registered with the ``console`` argument in this process, and whether
# each reads or writes, for strict dispatch and the tool index.
_targeted_tools: dict[str, Operation] = {}

# The registry this process's server was configured with. Set once at startup
# by the app runtime; None means one console (nothing in this module applies).
_registry: ConsoleRegistry | None = None

# A single-console server's own console, when setup named it and recorded its
# identity. Published for gateways, and confirmed before every login by the server's
# connection manager; otherwise the server runs as a single-console one.
_lone_console: dict[str, str | None] | None = None


class ConsoleTargetMissing(RuntimeError):
    """A console-routed object was used outside a targeted call while more than one console is configured."""


_console_log_records_installed = False


def _name_console_in_log_records() -> None:
    """Prefix every log line written during a call on one of several consoles with that console's handle.

    Core's connection managers and the vendor SDKs do not know which console
    they serve; the running call does. A record factory reaches every logger,
    whatever its handlers. Handles are lower-case letters, digits and hyphens,
    so the prefix cannot disturb ``%`` formatting.
    """
    global _console_log_records_installed
    if _console_log_records_installed:
        return
    _console_log_records_installed = True
    build = logging.getLogRecordFactory()

    def console_named_record(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = build(*args, **kwargs)
        target = _current_target.get()
        if target is not None and multi_console() and isinstance(record.msg, str):
            record.msg = f"[console {target.console}] {record.msg}"
        return record

    logging.setLogRecordFactory(console_named_record)


def set_console_registry(registry: ConsoleRegistry | None) -> None:
    """Record the consoles this server was configured with. Call once, before tools register."""
    global _registry
    if registry is not None and not isinstance(registry, ConsoleRegistry):
        raise TypeError("set_console_registry takes a ConsoleRegistry or None")
    _registry = registry
    if multi_console():
        _name_console_in_log_records()


def set_lone_console(handle: str | None, identity: str | None = None, default_site: str | None = None) -> None:
    """Record (or, with None, clear) the named console of a server that has only one."""
    global _lone_console
    _lone_console = None if handle is None else {"console": handle, "identity": identity, "default_site": default_site}


def published_consoles() -> list[dict[str, str | None]] | None:
    """The consoles this server serves, for gateways that route to it; None when it publishes none.

    With more than one console: every handle, its recorded identity and its
    default site. With one: that console, only when setup named it and recorded
    its identity. Hosts, ports and credentials are never published: a gateway
    names consoles, it never reaches them.
    """
    if _registry is not None and _registry.mode == "multi":
        return [
            {
                "console": profile.console,
                "identity": profile.identity.token if profile.identity is not None else None,
                "default_site": profile.default_site,
            }
            for profile in _registry
        ]
    if _lone_console is not None:
        return [dict(_lone_console)]
    return None


def targeted_tools() -> frozenset[str]:
    """Names of the tools registered to take ``console``."""
    return frozenset(_targeted_tools)


def targeted_operation(tool_name: str) -> Operation | None:
    """Whether a tool registered to take ``console`` reads or writes; ``None`` for any other tool."""
    return _targeted_tools.get(tool_name)


def active_console_registry() -> ConsoleRegistry | None:
    """The configured registry, or None when the server was not given one."""
    return _registry


def multi_console() -> bool:
    """Whether this server targets more than one console."""
    return _registry is not None and _registry.mode == "multi"


def current_target() -> Target | None:
    """The console and site the running call targets, or None outside a targeted call."""
    return _current_target.get()


@contextmanager
def targeted(target: Target) -> Iterator[Target]:
    """Run the enclosed code against *target*. Restores the previous target on exit."""
    if not isinstance(target, Target):
        raise TypeError("targeted takes a resolved Target")
    token = _current_target.set(target)
    try:
        yield target
    finally:
        _current_target.reset(token)


class _ConsoleRouted(Generic[T]):
    """A per-console object chosen by the current target on every attribute access."""

    __slots__ = ("_build", "_instances", "_label", "_registry")

    def __init__(self, registry: ConsoleRegistry, build: Callable[[ConsoleProfile], T], label: str) -> None:
        object.__setattr__(self, "_registry", registry)
        object.__setattr__(self, "_build", build)
        object.__setattr__(self, "_instances", {})
        object.__setattr__(self, "_label", label)

    def _resolve(self) -> T:
        target = _current_target.get()
        if target is None:
            raise ConsoleTargetMissing(
                f"{self._label} was used outside a call that names its console, and more than one console is configured"
            )
        instances: dict[str, T] = self._instances
        instance = instances.get(target.console)
        if instance is None:
            profile = self._registry.get(target.console)
            if profile is None:
                raise ConsoleTargetMissing(f"{self._label} has no console {target.console!r}")
            instance = self._build(profile)
            instances[target.console] = instance
        return instance

    def __getattr__(self, name: str) -> Any:
        return getattr(self._resolve(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._resolve(), name, value)

    def for_console(self, handle: str) -> T:
        """The instance for *handle*, for startup and shutdown work that visits every console."""
        with targeted(Target(console=handle)):
            return self._resolve()

    def __repr__(self) -> str:
        return f"<console-routed {self._label}>"


def console_routed(registry: ConsoleRegistry, build: Callable[[ConsoleProfile], T], *, label: str) -> T:
    """The object *build* makes for the current target's console.

    With one console this is simply ``build(profile)``: single-console servers
    keep a plain object. With more than one, it returns a handle that builds
    one instance per console on first use and routes every attribute access by
    :func:`current_target`.
    """
    if registry.mode == "single":
        return build(registry.only())
    return _ConsoleRouted(registry, build, label)  # type: ignore[return-value]


def console_parameter_schema(registry: ConsoleRegistry, operation: Operation) -> dict[str, Any]:
    """The JSON schema of the ``console`` argument for a tool of this kind."""
    handles = list(registry.handles())
    one = {"type": "string", "enum": handles}
    if operation == "write":
        return {**one, "description": "The console this change runs on. Required: name it."}
    return {
        "description": (
            f"The console to read from. Required: one console, a list of consoles, or {FAN_OUT!r} for every "
            "console (each result is labelled with its console)."
        ),
        "anyOf": [
            {"type": "string", "enum": [*handles, FAN_OUT]},
            {"type": "array", "items": one, "minItems": 1, "uniqueItems": True},
        ],
    }


def add_console_property(input_schema: Any, registry: ConsoleRegistry, operation: Operation) -> Any:
    """A copy of *input_schema* that requires ``console``."""
    if not isinstance(input_schema, dict):
        return input_schema
    properties = dict(input_schema.get("properties") or {})
    properties[CONSOLE_ARGUMENT] = console_parameter_schema(registry, operation)
    required = [name for name in input_schema.get("required") or [] if name != CONSOLE_ARGUMENT]
    return {**input_schema, "properties": properties, "required": [*required, CONSOLE_ARGUMENT]}


def _console_annotation(registry: ConsoleRegistry, operation: Operation) -> Any:
    handles = tuple(registry.handles())
    one = Literal[handles]  # type: ignore[valid-type]
    if operation == "write":
        return one
    return Literal[(*handles, FAN_OUT)] | list[one]  # type: ignore[valid-type]


def _with_console_parameter(signature: inspect.Signature, annotation: Any) -> inspect.Signature:
    parameters = [p for p in signature.parameters.values() if p.name != CONSOLE_ARGUMENT]
    console = inspect.Parameter(CONSOLE_ARGUMENT, inspect.Parameter.KEYWORD_ONLY, annotation=annotation)
    variadic = [p for p in parameters if p.kind is inspect.Parameter.VAR_KEYWORD]
    rest = [p for p in parameters if p.kind is not inspect.Parameter.VAR_KEYWORD]
    return signature.replace(parameters=[*rest, console, *variadic])


def _labelled(result: Any, target: Target) -> Any:
    if isinstance(result, dict):
        return {**result, "target": target.label()}
    return result


def targeting_tool_decorator(
    tool_decorator: Callable[..., Any],
    *,
    tool_name: str,
    operation: Operation,
    registry: ConsoleRegistry,
) -> Callable[..., Any]:
    """A ``tool(...)`` decorator transformer that makes ``console`` the first thing a call settles.

    Apply it before (outside) the gate and connection transformers, so the
    target is set when they run.
    """
    annotation = _console_annotation(registry, operation)

    def tool(*d_args: Any, **d_kwargs: Any) -> Callable[[Callable[..., Any]], Any]:
        register = tool_decorator(*d_args, **d_kwargs)

        def decorator(func: Callable[..., Any]) -> Any:
            @wraps(func)
            async def targeted_call(*args: Any, **kwargs: Any) -> Any:
                requested = kwargs.pop(CONSOLE_ARGUMENT, None)
                try:
                    targets = resolve_targets(registry, requested, operation=operation)
                except TargetRefused as refused:
                    result: dict[str, Any] = {
                        "success": False,
                        "error": f"Failed to run {tool_name}: {refused}",
                        "refused": refused.code,
                    }
                    if operation == "write":
                        result["mutation_applied"] = False
                    return result
                if not isinstance(requested, list) and requested != FAN_OUT:
                    (target,) = targets
                    with targeted(target):
                        return _labelled(await func(*args, **kwargs), target)
                entries = []
                for target in targets:
                    try:
                        with targeted(target):
                            outcome = await func(*args, **dict(kwargs))
                    except Exception as error:  # One console's failure must not lose the others' results.
                        # The class only: transport errors can carry the console's address.
                        logger.warning(
                            "[console] %s failed on console %r: %s", tool_name, target.console, type(error).__name__
                        )
                        outcome = {"success": False, "error": f"Failed to run {tool_name}: {type(error).__name__}"}
                    entry: dict[str, Any] = dict(target.label())
                    if isinstance(outcome, dict):
                        entry.update(outcome)
                    else:
                        entry.update({"success": True, "data": outcome})
                    entries.append(entry)
                # The same two counts the cloud worker reports for a fan-out.
                succeeded = sum(1 for entry in entries if entry.get("success") is True)
                return {
                    "success": True,
                    "data": {"results": entries, "consoles_total": len(entries), "consoles_succeeded": succeeded},
                }

            _targeted_tools[tool_name] = operation
            targeted_call.__signature__ = _with_console_parameter(  # type: ignore[attr-defined]
                inspect.signature(func), annotation
            )
            return register(targeted_call)

        return decorator

    return tool
