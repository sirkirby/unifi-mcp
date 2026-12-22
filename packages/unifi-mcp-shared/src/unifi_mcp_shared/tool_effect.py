"""What running a tool can do: read, change or disrupt.

An MCP client asks, allows or blocks per tool, so a dispatcher that runs
anything under one name defeats its controls. The meta-tools have one
dispatcher per effect, and each runs only tools of its own.

``tool_effect_cases.json`` holds the rule's cases. The cloud worker implements
the same rule and is tested against the same file: change them together.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

ToolEffect = Literal["read", "change", "disrupt"]
EFFECTS: tuple[ToolEffect, ...] = ("read", "change", "disrupt")

EFFECT_MEANING: dict[str, str] = {
    "read": "only reads",
    "change": "is an ordinary change",
    "disrupt": "can delete something, interrupt service, or change who gets in or what is protected",
}


def tool_effect(annotations: Mapping[str, Any] | None, permission_action: str | None, risk: str | None) -> ToolEffect:
    """Classify one tool by what it declares.

    A tool that declares nothing counts as disruptive, as MCP's own default for
    ``destructiveHint`` does.
    """
    hints = annotations or {}
    destructive = hints.get("destructiveHint")
    if hints.get("readOnlyHint") is True and permission_action in (None, "read"):
        return "read"
    if permission_action == "delete" or destructive is True or (risk is not None and risk != "none"):
        return "disrupt"
    return "change" if destructive is False or permission_action is not None else "disrupt"
