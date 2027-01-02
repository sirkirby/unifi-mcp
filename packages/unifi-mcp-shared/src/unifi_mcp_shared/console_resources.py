"""MCP resources on a server with one console or several, registered one way.

With one console a resource is registered exactly as written. With more than
one, its URI names the console right after the scheme (Core's rule, see
:mod:`unifi_core.targeting.resources`)::

    protect://events/stream  ->  protect://consoles/{console}/events/stream

:func:`console_resource` registers that template, and for a resource with no
variables of its own also one concrete URI per console, so fixed resources
stay in ``resources/list``. Every read resolves the console with Core's rules
before the resource function runs, then runs it with :func:`current_target`
set, exactly as a tool call that named the console: console-routed managers
reach that console and no other. A read naming ``"*"`` or an unknown console
is refused before any I/O, and so is a read whose URI names no console
(:func:`unrouted_resource_refusal`, which the shared server applies to a read
nothing registered matches).

Tool results that point at a resource use :func:`resource_uri_for_call`, so
the URI they hand out names the console the call ran on.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from functools import wraps
from typing import Any, TypeVar

from mcp.server.mcpserver.exceptions import ResourceError
from mcp.server.mcpserver.utilities.context_injection import find_context_parameter
from unifi_core.targeting import (
    CONSOLE_URI_VARIABLE,
    TargetRefused,
    console_resource_uri,
    resolve_resource_console,
    resolve_resource_target,
)

from unifi_mcp_shared.console_targeting import (
    CONSOLE_ARGUMENT,
    active_console_registry,
    current_target,
    multi_console,
    targeted,
)

__all__ = ["console_resource", "resource_uri_for_call", "unrouted_resource_refusal"]

_F = TypeVar("_F", bound=Callable[..., Any])


def resource_uri_for_call(uri: str) -> str:
    """*uri* as the running call's console serves it: unchanged with one console."""
    target = current_target()
    if not multi_console() or target is None:
        return uri
    return console_resource_uri(uri, target.console)


def _refusal(name: str, refused: TargetRefused) -> ResourceError:
    # Fixed text from Core's rules; it names console handles only, never hosts.
    return ResourceError(f"Failed to read {name}: {refused} (refused: {refused.code})")


def unrouted_resource_refusal(uri: str) -> ResourceError | None:
    """Core's refusal for a read no registration matched, or ``None`` to report it as not found.

    With more than one console, every resource is registered under the console
    its URI names, so a URI naming none (or ``"*"``, or an unknown console)
    matches nothing. The caller is told why, with the contract's code, instead
    of a bare unknown resource. With one console, or a URI naming a configured
    console, a miss is simply not found.
    """
    if not multi_console():
        return None
    try:
        resolve_resource_target(active_console_registry(), uri)
    except TargetRefused as refused:
        return _refusal("the resource", refused)
    return None


def _read_on(registry: Any, name: str, console: str, func: Callable[..., Any], kwargs: dict[str, Any]) -> Any:
    try:
        target = resolve_resource_console(registry, console)
    except TargetRefused as refused:
        raise _refusal(name, refused) from None

    async def run() -> Any:
        with targeted(target):
            result = func(**kwargs)
            return await result if inspect.isawaitable(result) else result

    return run()


def _with_console(func: Callable[..., Any]) -> inspect.Signature:
    signature = inspect.signature(func)
    console = inspect.Parameter(CONSOLE_ARGUMENT, inspect.Parameter.KEYWORD_ONLY, annotation=str)
    return signature.replace(parameters=[*signature.parameters.values(), console])


def console_resource(server: Any, uri: str, *, name: str, **options: Any) -> Callable[[_F], _F]:
    """``server.resource(uri, name=name, **options)``, addressed by console when there are several.

    Register at startup, after the console registry is set. *uri* is the
    resource's own URI; its template variables are the function's parameters,
    as for ``server.resource``. The function must not take ``console``.

    Raises:
        ValueError: *uri* uses the ``{console}`` variable, is not
            ``scheme://path``, or starts with the ``consoles`` segment.
    """
    if CONSOLE_URI_VARIABLE in uri:
        raise ValueError(f"a resource's own URI cannot use the {CONSOLE_URI_VARIABLE} variable")
    # Checks the URI's form with one console too, so a server never starts
    # with a resource it could not serve once a second console is added.
    console_resource_uri(uri, CONSOLE_URI_VARIABLE)

    def register(func: _F) -> _F:
        registry = active_console_registry()
        if not multi_console():
            server.resource(uri, name=name, **options)(func)
            return func
        if CONSOLE_ARGUMENT in inspect.signature(func).parameters:
            raise ValueError(f"a resource function cannot take {CONSOLE_ARGUMENT!r}")

        @wraps(func)
        async def any_console(*args: Any, **kwargs: Any) -> Any:
            console = kwargs.pop(CONSOLE_ARGUMENT)
            return await _read_on(registry, name, console, func, kwargs)

        any_console.__signature__ = _with_console(func)  # type: ignore[attr-defined]
        # A new dict: ``wraps`` shares the function's own, which must not gain ``console``.
        any_console.__annotations__ = {**getattr(func, "__annotations__", {}), CONSOLE_ARGUMENT: str}
        server.resource(console_resource_uri(uri, CONSOLE_URI_VARIABLE), name=name, **options)(any_console)

        context = find_context_parameter(func)
        if any(parameter != context for parameter in inspect.signature(func).parameters):
            return func
        # A fixed resource: one listed URI per console, read the same way.
        for handle in registry.handles():

            def bind(handle: str = handle) -> Callable[..., Any]:
                @wraps(func)
                async def one_console(**kwargs: Any) -> Any:
                    return await _read_on(registry, name, handle, func, kwargs)

                return one_console

            server.resource(console_resource_uri(uri, handle), name=f"{name} ({handle})", **options)(bind())
        return func

    return register
