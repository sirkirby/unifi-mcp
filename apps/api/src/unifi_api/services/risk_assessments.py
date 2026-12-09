"""Core's checks for the actions whose risk a request-only preview cannot show.

A ``reachability`` action's preview carries core's ``reachability`` block:
what the change could cut off from the controller, and the checks that passed.
An action whose inputs need the destructive gate (turning off a Protect AI
library, an auto-backup retention that prunes backups) runs core's refusal
check. Each entry calls the same Core method the MCP tool's preview calls,
with the keyword arguments the action's write method receives, and returns
the fields it adds to the preview. A check that refuses raises; the API
returns core's reason unchanged.

The API runs the check for the preview and again inside the write turn before
a confirmed call, so a refusal reaches the caller as core's reason rather
than as a failed write. Core's write methods check once more themselves.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from unifi_core.exceptions import UniFiValidationError
from unifi_core.protect.managers.ai_manager import AiPolicyGateRefused

Assessor = Callable[[Any, dict[str, Any]], Awaitable[dict[str, Any]]]

# What core raises when it refuses a request it can see is unsafe.
CORE_REFUSALS: tuple[type[Exception], ...] = (UniFiValidationError, AiPolicyGateRefused)


async def _device_ip_settings(manager: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    change = await manager.preview_device_ip_settings(**kwargs)
    return {
        "current_state": change.get("current"),
        "current_address": change.get("ip"),
        "reachability": change.get("reachability"),
    }


async def _network_change(manager: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    # Without update_data this assesses deleting the network.
    return {"reachability": await manager.assess_network_change(kwargs["network_id"], kwargs.get("update_data"))}


async def _radio_change(manager: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    # The antenna is device-wide and changes no radio setting; the MCP tool leaves it out the same way.
    updates = {key: value for key, value in (kwargs.get("updates") or {}).items() if key != "antenna_id"}
    return {"reachability": await manager.assess_radio_update(kwargs["device_mac"], kwargs["radio_id"], updates)}


async def _outlet_change(manager: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    return {
        "reachability": await manager.assess_outlet_state(
            kwargs["device_mac"], kwargs["outlet_index"], kwargs["relay_state"]
        )
    }


async def _port_overrides(manager: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    plan = await manager.plan_port_overrides(
        kwargs["device_mac"], kwargs["port_overrides"], kwargs.get("remove_port_idxs")
    )
    return {"reachability": plan.get("reachability")}


async def _port_profile_change(manager: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    # Without update_data this assesses deleting the profile.
    return {"reachability": await manager.assess_port_profile_change(kwargs["profile_id"], kwargs.get("update_data"))}


async def _autobackup_retention(manager: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    await manager.check_autobackup_retention(kwargs["settings"])
    return {}


async def _ai_policy(manager: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    plan = await manager.update_ai_policy(kwargs["policy_type"], kwargs["enabled"])
    return {"current_state": plan.get("current_state")}


RISK_ASSESSORS: dict[str, Assessor] = {
    # reachability
    "unifi_set_device_ip_settings": _device_ip_settings,
    "unifi_update_network": _network_change,
    "unifi_delete_network": _network_change,
    "unifi_update_device_radio": _radio_change,
    "unifi_set_outlet_state": _outlet_change,
    "unifi_set_switch_port_profile": _port_overrides,
    "unifi_configure_port_mirror": _port_overrides,
    "unifi_configure_port_aggregation": _port_overrides,
    "unifi_update_port_profile": _port_profile_change,
    "unifi_delete_port_profile": _port_profile_change,
    # inputs that need the destructive gate
    "unifi_update_autobackup_settings": _autobackup_retention,
    "protect_update_ai_policy": _ai_policy,
}
