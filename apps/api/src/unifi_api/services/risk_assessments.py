"""Core's checks for the actions whose risk a request-only preview cannot show.

A ``reachability`` action's preview carries core's ``reachability`` block:
what the change could cut off from the controller, and the checks that passed.
An action whose inputs need the destructive gate (turning off a Protect AI
library, an auto-backup retention that prunes backups) runs core's refusal
check. Each entry calls the same Core method the MCP tool's preview calls,
with the keyword arguments the action's write method receives, and returns
the fields it adds to the preview. A check that refuses raises; the API
returns core's reason without the values the caller submitted
(:func:`value_free_reason`).

The API runs the check for the preview and again inside the write turn before
a confirmed call, so a refusal reaches the caller as core's reason rather
than as a failed write. Core's write methods check once more themselves.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterator, Mapping
from typing import Any

from unifi_core.exceptions import UniFiValidationError
from unifi_core.protect.managers.ai_manager import AiManager, AiPolicyGateRefused, ai_policy_off_refusal

Assessor = Callable[[Any, dict[str, Any]], Awaitable[dict[str, Any]]]


class CoreCheckRefused(Exception):
    """A core rule, applied here, refused the request; the message is core's reason."""


# What core raises when it refuses a request it can see is unsafe.
CORE_REFUSALS: tuple[type[Exception], ...] = (UniFiValidationError, AiPolicyGateRefused, CoreCheckRefused)


def _submitted_strings(value: Any, path: str, enum: frozenset[str]) -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        if value not in enum:
            for form in {value, value.strip()}:
                if form:
                    yield path, form
    elif isinstance(value, Mapping):
        for key, item in value.items():
            yield from _submitted_strings(item, f"{path}.{key}", frozenset())
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            yield from _submitted_strings(item, f"{path}[{index}]", frozenset())


def value_free_reason(reason: str, input_schema: Mapping[str, Any], args: Mapping[str, Any]) -> str:
    """Core's refusal with every submitted string replaced by the name of its field.

    Some refusals quote what was sent (``ip 'x' is not an IPv4 address``). The
    reason reaches the HTTP body and the durable audit row, and a credential
    pasted into the wrong field must reach neither. A schema enum value is
    fixed vocabulary, not caller text, so it stays; numbers and booleans are
    typed by the schema and carry no text.
    """
    properties = input_schema.get("properties") or {}
    found: list[tuple[str, str]] = []
    for name, value in args.items():
        schema = properties.get(name) if isinstance(properties, Mapping) else None
        enum = frozenset(item for item in (schema or {}).get("enum", ()) if isinstance(item, str))
        found.extend(_submitted_strings(value, name, enum))
    # Longest first, so a value inside another is not replaced in pieces.
    for path, text in sorted(found, key=lambda item: len(item[1]), reverse=True):
        reason = re.sub(rf"(?<![A-Za-z0-9_]){re.escape(text)}(?![A-Za-z0-9_])", f"<{path}>", reason)
    return reason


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
    found = {"reachability": plan.get("reachability")}
    expanded = plan.get("profile_expanded_ports")
    if expanded:
        # The write replaces these ports' profile with its settings; say so before it is confirmed.
        found["profile_expanded_ports"] = {str(port): profile for port, profile in sorted(expanded.items())}
    return found


async def _port_profile_change(manager: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    # Without update_data this assesses deleting the profile.
    return {"reachability": await manager.assess_port_profile_change(kwargs["profile_id"], kwargs.get("update_data"))}


async def _autobackup_retention(manager: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    await manager.check_autobackup_retention(kwargs["settings"])
    return {}


async def _ai_policy(manager: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    policy_type, enabled = kwargs["policy_type"], kwargs["enabled"]
    policies = await manager.list_ai_policies()
    try:
        # Core's rule for which policy a switch may act on (one NVR-wide row with
        # a boolean switch). Its refusals are plain ValueError on core 0.4.116,
        # as are the write's verification failures, so only this call maps to a
        # refusal.
        current = AiManager._require_toggleable([p for p in policies if p.type == policy_type], policy_type)
    except ValueError as e:
        raise CoreCheckRefused(str(e)) from None
    refusal = ai_policy_off_refusal(policy_type, current.enabled, enabled)
    if refusal:
        raise AiPolicyGateRefused(refusal)
    return {"current_state": {"enabled": current.enabled}}


async def _refused_credential_change(manager: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    # Core refuses both, also as a preview: without this the API would offer to confirm them.
    if "credential_id" in kwargs:
        return {"current_state": await manager.revoke_credential(**kwargs)}
    return {"current_state": await manager.create_credential(kwargs["credential_type"], kwargs["data"])}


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
    # always refused
    "access_create_credential": _refused_credential_change,
    "access_revoke_credential": _refused_credential_change,
}
