"""The most a server's tools may do, whoever asks: only read, also change, or also disrupt.

``UNIFI_MAX_EFFECT=read|change|disrupt`` sets it. Unset or empty means
``disrupt``: no limit, as before the setting existed. Any other value stops the
server, because running without the limit someone meant to set would allow more
than they chose.

It uses each tool's own effect (see ``tool_effect``) and only ever takes away:
read-only mode, the policy gates, previews and confirmation all still apply.
"""

from __future__ import annotations

import os

from unifi_mcp_shared.tool_effect import EFFECT_MEANING, EFFECTS, ToolEffect

EFFECT_LIMIT_VAR = "UNIFI_MAX_EFFECT"
OVER_LIMIT = "over_limit"

LIMIT_MEANING: dict[ToolEffect, str] = {
    "read": "run only tools that read",
    "change": "run only tools that read or make ordinary changes",
    "disrupt": "run every tool",
}


def effect_limit() -> ToolEffect:
    """The limit this server runs with. Raises ValueError for a value that is not one."""
    value = os.environ.get(EFFECT_LIMIT_VAR, "").strip().lower()
    if not value:
        return "disrupt"
    for effect in EFFECTS:
        if value == effect:
            return effect
    raise ValueError(f"{EFFECT_LIMIT_VAR} must be {', '.join(EFFECTS[:-1])} or {EFFECTS[-1]}")


def within_limit(effect: ToolEffect, limit: ToolEffect) -> bool:
    return EFFECTS.index(effect) <= EFFECTS.index(limit)


def limit_denial(tool_name: str, effect: ToolEffect, limit: ToolEffect) -> str:
    """Why a tool over the limit was refused, for the person to act on."""
    return (
        f"{tool_name} {EFFECT_MEANING[effect]}, and this server is set to {LIMIT_MEANING[limit]}. "
        f"Its owner decides that, with {EFFECT_LIMIT_VAR} or the home container's setup. Nothing was sent."
    )
