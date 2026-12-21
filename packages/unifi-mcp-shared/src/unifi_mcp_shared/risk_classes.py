"""Checks that every tool that can change state carries a reviewed risk class.

Each server keeps a ``RISK_CLASSES`` map in its ``categories`` module: tool
name to ``"erases_data"``, ``"reachability"`` or ``"none"``, with an entry for
every create, update or delete tool. A tool declares its class at registration
(``risk=...``), and the generated manifest records it. These checks compare the
two, so adding a write tool or changing its class is a reviewed edit, and a
write tool nobody classified fails CI.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from unifi_core.policy_gate import RISK_CLASSES, RISK_ERASES_DATA, RISK_NONE, RISK_REACHABILITY

MUTATING_ACTIONS = frozenset({"create", "update", "delete"})

# Description words that mean the class must be declared.
_ERASES_WORDS = re.compile(r"\b(erase[sd]?|erasing|wipe[sd]?|wiping)\b", re.IGNORECASE)
_REACHABILITY_WORDS = re.compile(r"\bunreachable\b|\bre-?adopt\w*|\bmanagement network\b", re.IGNORECASE)


def mutating_tools(manifest_tools: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The manifest entries of tools that can change state, by name."""
    return {
        str(tool["name"]): tool
        for tool in manifest_tools
        if isinstance(tool, Mapping) and str(tool.get("permission_action") or "").lower() in MUTATING_ACTIONS
    }


def unclassified_tools(manifest_tools: Iterable[Mapping[str, Any]], risk_classes: Mapping[str, str]) -> list[str]:
    """Write tools whose map entry is missing or is not a valid risk class."""
    return sorted(name for name in mutating_tools(manifest_tools) if risk_classes.get(name) not in RISK_CLASSES)


def risk_classification_problems(
    manifest_tools: Iterable[Mapping[str, Any]],
    risk_classes: Mapping[str, str],
) -> list[str]:
    """Every way the manifest and the reviewed map disagree. Empty means they match."""
    tools = mutating_tools(manifest_tools)
    problems: list[str] = []
    for name in sorted(tools):
        declared = tools[name].get("risk")
        reviewed = risk_classes.get(name)
        if not declared:
            problems.append(f"{name} can change state but declares no risk class at registration; add risk=...")
        if reviewed is None:
            problems.append(f"{name} can change state but has no RISK_CLASSES entry")
        elif reviewed not in RISK_CLASSES:
            problems.append(f"{name} is classified {reviewed!r}; use one of {sorted(RISK_CLASSES)}")
        elif declared and declared != reviewed:
            problems.append(f"{name} registers risk={declared!r} but RISK_CLASSES says {reviewed!r}")
    for name in sorted(set(risk_classes) - set(tools)):
        problems.append(f"{name} is in RISK_CLASSES but is not a create, update or delete tool in the manifest")
    return problems


def risk_wording_problems(manifest_tools: Iterable[Mapping[str, Any]]) -> list[str]:
    """Write tools whose description describes a risk their class does not declare."""
    problems: list[str] = []
    for name, tool in sorted(mutating_tools(manifest_tools).items()):
        description = str(tool.get("description") or "")
        declared = tool.get("risk") or RISK_NONE
        if _ERASES_WORDS.search(description) and declared != RISK_ERASES_DATA:
            problems.append(f"{name} says it erases data but declares risk={declared!r}")
        if _REACHABILITY_WORDS.search(description) and declared not in (RISK_REACHABILITY, RISK_ERASES_DATA):
            problems.append(f"{name} says it can cut a device off but declares risk={declared!r}")
    return problems
