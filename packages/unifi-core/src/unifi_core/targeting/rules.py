"""The targeting rules every surface applies before a request does any I/O.

These are pure functions over a :class:`~unifi_core.targeting.model.ConsoleRegistry`.
The MCP servers, the API server and the cloud worker (through the versioned
contract in ``contract_v1.json``) refuse and expand requests the same way:

* **Single mode** (one console): a request that names no console runs on it.
  Naming it, or asking for every console on a read, is accepted too.
* **Multi mode**: every request, read or write, names its console. There is no
  default console and no "only one is visible" shortcut. A missing or unknown
  console is refused.
* **Fan-out is explicit**: a read may ask for every console (``"*"``) or a list
  of handles. It expands to one :class:`Target` per console, and each result
  row carries its target. A write can never fan out: it always names exactly
  one console as a string.
* **Read vs write** comes from the tool's declared ``permission_action`` and
  risk class, never from an MCP ``readOnlyHint``. A tool with no declared
  action is refused rather than guessed.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from unifi_core.policy_gate import RISK_CLASSES, RISK_NONE
from unifi_core.targeting.model import ConsoleRegistry, Target, is_console_handle, is_valid_site

__all__ = [
    "FAN_OUT",
    "READ_ACTION",
    "WRITE_ACTIONS",
    "Operation",
    "TargetRefused",
    "is_valid_site",
    "operation_for",
    "resolve_targets",
]

FAN_OUT = "*"
READ_ACTION = "read"
WRITE_ACTIONS = frozenset({"create", "update", "delete"})

Operation = Literal["read", "write"]

PREVIEW_REFUSAL_CODE = "preview_required"
"""The ``refused`` code of a confirmed write whose preview_token is missing or not accepted."""

RefusalCode = Literal[
    "target_required",
    "unknown_console",
    "fan_out_write",
    "invalid_target",
    "unclassified_tool",
]


class TargetRefused(ValueError):
    """A request was refused before any I/O because of where it asked to run.

    ``code`` is stable and part of the contract; ``str()`` is for people and
    names console handles only, never hosts.
    """

    def __init__(self, code: RefusalCode, message: str) -> None:
        super().__init__(message)
        self.code: RefusalCode = code


def operation_for(permission_action: object, risk: object = None) -> Operation:
    """Whether a tool reads or writes, from its declared classification only.

    Both values are compared exactly, as declared at registration (lower case,
    no surrounding space). A declared ``read`` with no risk class (or ``none``)
    reads. ``create``, ``update`` and ``delete`` write, and so does anything
    carrying a risk class other than ``none``. Anything else is refused: a tool
    has to say what it does before it can be targeted.
    """
    if risk is not None and not (isinstance(risk, str) and risk in RISK_CLASSES):
        raise TargetRefused("unclassified_tool", f"the risk class must be one of {sorted(RISK_CLASSES)}")
    if not isinstance(permission_action, str):
        raise TargetRefused("unclassified_tool", "the tool's declared action must be text")
    if permission_action in WRITE_ACTIONS:
        return "write"
    if permission_action == READ_ACTION:
        return "read" if risk in (None, RISK_NONE) else "write"
    raise TargetRefused(
        "unclassified_tool",
        "the tool declares no read, create, update or delete action, so where it may run cannot be decided",
    )


def resolve_targets(
    registry: ConsoleRegistry,
    console: Any = None,
    *,
    operation: Operation,
    site: str | None = None,
) -> tuple[Target, ...]:
    """Turn a request's ``console`` and ``site`` into the targets it runs on.

    ``console`` is ``None``, one handle, ``"*"`` or a list of handles. A write
    always returns exactly one target. ``site``, when given, applies to every
    target; otherwise each console's default site is used. Nothing is trimmed
    or case-folded.

    Checks run in this order, and the first failure is the refusal:

    1. ``operation`` is ``read`` or ``write``;
    2. ``site``, when given, is valid (:func:`is_valid_site`);
    3. the form of ``console``: missing (refused in multi mode), a string,
       ``"*"`` or a list. A fan-out form on a write is refused before the
       list itself is examined; then an empty list, a non-string element,
       ``"*"`` inside a list and a repeated name;
    4. each named console is configured, in request order.

    Raises:
        TargetRefused: The request cannot run as asked. Nothing has been sent.
    """
    if operation not in ("read", "write"):
        raise TargetRefused("invalid_target", "operation must be 'read' or 'write'")
    if site is not None and not is_valid_site(site):
        raise TargetRefused(
            "invalid_target", "site must be 1-128 characters with no control characters and no surrounding spaces"
        )

    handles = _requested_handles(registry, console, operation)
    targets = []
    for handle in handles:
        profile = registry.get(handle)
        if profile is None:
            # Only a well-formed handle is echoed: anything else is caller text of any length.
            named = f"console {handle!r}" if is_console_handle(handle) else "that console"
            raise TargetRefused(
                "unknown_console",
                f"{named} is not configured; configured consoles: {', '.join(registry.handles())}",
            )
        targets.append(Target(console=handle, site=site if site is not None else profile.default_site))
    return tuple(targets)


def _requested_handles(registry: ConsoleRegistry, console: Any, operation: Operation) -> Sequence[str]:
    if console is None:
        if registry.mode == "single":
            return (registry.only().console,)
        raise TargetRefused(
            "target_required",
            f"more than one console is configured, so every request must name one: {', '.join(registry.handles())}",
        )
    if isinstance(console, str):
        if console != FAN_OUT:
            return (console,)
        if operation == "write":
            raise TargetRefused("fan_out_write", "a change runs on exactly one console; name it")
        return registry.handles()
    if isinstance(console, (list, tuple)):
        if operation == "write":
            raise TargetRefused("fan_out_write", "a change runs on exactly one console; name it as a single value")
        if not console:
            raise TargetRefused("invalid_target", "a list of consoles must name at least one")
        if not all(isinstance(item, str) for item in console):
            raise TargetRefused("invalid_target", "a list of consoles holds console names only")
        if FAN_OUT in console:
            raise TargetRefused("invalid_target", f"{FAN_OUT!r} stands alone, not inside a list")
        if len(set(console)) != len(console):
            raise TargetRefused("invalid_target", "a list of consoles names each console once")
        return tuple(console)
    raise TargetRefused("invalid_target", "console must be a console name, a list of names, or '*'")
