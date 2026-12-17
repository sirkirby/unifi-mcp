"""Which console an MCP resource URI is read from.

A tool names its console in an argument; a resource has only its URI. With
more than one console the console is part of the URI, right after the scheme::

    protect://events/stream                  one console: unchanged
    protect://consoles/barn/events/stream    the console named barn

The fixed ``consoles`` segment keeps a console handle from ever being read as
the first segment of a resource's own path (a console named ``events`` or
``cameras``). No resource's own URI may start with that segment.

A resource is one document from one console. It never fans out: ``"*"`` and
lists are refused, and a reader that wants several consoles reads several URIs.

A server with one console hands out its resources' own URIs (a snapshot
index, a subscribe call). A consumer that routes for several consoles labels
such a result with :func:`resource_uris_from_console`, so every URI in it can
be read back through that consumer as written.

These are pure functions over a :class:`~unifi_core.targeting.model.ConsoleRegistry`,
held to ``resource_cases``, ``resource_uri_cases`` and ``resource_label_cases``
in the targeting contract so every surface that
serves or forwards resources reads URIs the same way. URIs are compared exactly
as given: nothing is percent-decoded, trimmed or case-folded.
"""

from __future__ import annotations

import re

from unifi_core.targeting.model import ConsoleRegistry, Target, is_console_handle
from unifi_core.targeting.rules import FAN_OUT, TargetRefused, resolve_targets

__all__ = [
    "CONSOLE_URI_VARIABLE",
    "RESOURCE_CONSOLE_SEGMENT",
    "console_resource_uri",
    "resolve_resource_console",
    "resolve_resource_target",
    "resource_uri_served",
    "resource_uris_from_console",
    "split_console_resource_uri",
]

RESOURCE_CONSOLE_SEGMENT = "consoles"
# The template variable a server registers in place of a handle, so one
# template serves every console it has.
CONSOLE_URI_VARIABLE = "{console}"

_URI_RE = re.compile(r"([a-z][a-z0-9+.-]*)://(.+)", re.DOTALL)
_PREFIX = f"{RESOURCE_CONSOLE_SEGMENT}/"
# A simple template variable, {name}; the only expression a label match expands.
_VARIABLE_RE = re.compile(r"\{([A-Za-z0-9_]+)\}")


def _parts(uri: object) -> tuple[str, str] | None:
    match = _URI_RE.fullmatch(uri) if isinstance(uri, str) else None
    return (match.group(1), match.group(2)) if match else None


def _names_console(rest: str) -> bool:
    return rest == RESOURCE_CONSOLE_SEGMENT or rest.startswith(_PREFIX)


def console_resource_uri(uri: str, console: str) -> str:
    """*uri* read from *console*: a handle, or :data:`CONSOLE_URI_VARIABLE` for a template.

    Raises:
        ValueError: *uri* is not ``scheme://path``, already starts with the
            ``consoles`` segment, or *console* is neither a handle nor the
            template variable. These are programming errors, not requests.
    """
    parts = _parts(uri)
    if parts is None:
        raise ValueError("a resource URI is scheme://path with a lower-case scheme")
    scheme, rest = parts
    if _names_console(rest):
        raise ValueError(f"a resource's own URI cannot start with the {RESOURCE_CONSOLE_SEGMENT!r} segment")
    if console != CONSOLE_URI_VARIABLE and not is_console_handle(console):
        raise ValueError("console must be a console handle or the {console} template variable")
    return f"{scheme}://{_PREFIX}{console}/{rest}"


def split_console_resource_uri(uri: object) -> tuple[str | None, str]:
    """The console a URI names (``None`` when it names none) and the resource's own URI.

    The console is returned exactly as written, valid or not; deciding whether
    it may be read is :func:`resolve_resource_target`'s job.

    Raises:
        TargetRefused: ``invalid_target`` when *uri* is not ``scheme://path``,
            or names a console without a resource after it.
    """
    parts = _parts(uri)
    if parts is None:
        raise TargetRefused("invalid_target", "a resource URI is scheme://path with a lower-case scheme")
    scheme, rest = parts
    if not _names_console(rest):
        return None, f"{scheme}://{rest}"
    console, separator, path = rest[len(_PREFIX) :].partition("/")
    if not console or not separator or not path:
        raise TargetRefused(
            "invalid_target",
            f"a resource URI that names a console continues with the resource: scheme://{_PREFIX}<console>/<resource>",
        )
    return console, f"{scheme}://{path}"


def resolve_resource_target(registry: ConsoleRegistry, uri: object) -> tuple[Target, str]:
    """The console and site a resource read runs on, and the resource's own URI.

    Checks run in this order, and the first failure is the refusal:

    1. the URI's form (:func:`split_console_resource_uri`);
    2. a URI that names no console: accepted with one console, refused
       (``target_required``) with more than one;
    3. ``"*"`` as the console: refused (``invalid_target``), since a resource
       is read from one console;
    4. the console is configured (``unknown_console``), as for any read.

    With one console, a URI that names it is accepted too, as a tool call
    that names it is.

    Raises:
        TargetRefused: The read cannot run as asked. Nothing has been sent.
    """
    console, base = split_console_resource_uri(uri)
    if console is None and registry.mode == "multi":
        raise TargetRefused(
            "target_required",
            f"more than one console is configured, so a resource URI must name one after the scheme, "
            f"as scheme://{_PREFIX}<console>/<resource>; configured consoles: {', '.join(registry.handles())}",
        )
    return resolve_resource_console(registry, console), base


def resolve_resource_console(registry: ConsoleRegistry, console: str | None) -> Target:
    """The target of a resource read whose URI named *console* (``None``: it named none).

    Steps 3 and 4 of :func:`resolve_resource_target`, for a server whose URI
    template has already taken the console out of a well-formed URI.

    Raises:
        TargetRefused: The read cannot run as asked. Nothing has been sent.
    """
    if console == FAN_OUT:
        raise TargetRefused("invalid_target", "a resource is read from one console; name it in the URI")
    (target,) = resolve_targets(registry, console, operation="read")
    return target


def resource_uri_served(uri: str, resource: str) -> bool:
    """Whether *uri* is the resource *resource* names: that URI, or one its template produces.

    *resource* is a resource's own URI as its server registered it. A simple
    template variable (``{name}``) stands for one or more characters other
    than ``/``, ``?`` and ``#``. A template with any other expression, or a
    *resource* that names a console, serves no URI here: this match decides
    which strings are labelled, so it errs toward leaving a string alone.
    """
    parts = _parts(resource)
    if parts is None or _names_console(parts[1]):
        return False
    if "{" not in resource and "}" not in resource:
        return uri == resource
    pattern = ""
    index = 0
    for match in _VARIABLE_RE.finditer(resource):
        literal = resource[index : match.start()]
        if "{" in literal or "}" in literal:
            return False
        pattern += re.escape(literal) + "[^/?#]+"
        index = match.end()
    tail = resource[index:]
    if "{" in tail or "}" in tail:
        return False
    return re.fullmatch(pattern + re.escape(tail), uri, re.DOTALL) is not None


def resource_uris_from_console(value: object, console: str, resources: list[str] | tuple[str, ...]) -> object:
    """*value*, a JSON value read from *console*, with its resource URIs naming that console.

    A consumer that routes for several consoles labels what it read from a
    server with one console, whose URIs name none. Every string in *value*
    (an object's values and an array's items, at any depth) that is exactly a
    URI one of *resources* serves (:func:`resource_uri_served`) becomes
    :func:`console_resource_uri` of it on *console*. Object keys, strings that
    only contain a URI, and URIs that already name a console are left as they
    are, and so is everything else. *value* is not changed; a new value is
    returned.

    Raises:
        ValueError: *console* is not a console handle (a programming error).
    """
    if not is_console_handle(console):
        raise ValueError("resource URIs are labelled with a console handle")

    def label(item: object) -> object:
        if isinstance(item, str):
            parts = _parts(item)
            if parts is not None and not _names_console(parts[1]):
                if any(resource_uri_served(item, resource) for resource in resources):
                    return console_resource_uri(item, console)
            return item
        if isinstance(item, dict):
            return {key: label(entry) for key, entry in item.items()}
        if isinstance(item, list):
            return [label(entry) for entry in item]
        return item

    return label(value)
