"""Agents often send a list where a tool takes comma-separated text. Both mean the same."""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from typing import get_type_hints
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import TypeAdapter, ValidationError

import unifi_network_mcp.tools as tools
from unifi_network_mcp.runtime import server


def _options():
    for found in pkgutil.iter_modules(tools.__path__):
        module = importlib.import_module(f"{tools.__name__}.{found.name}")
        for name, function in inspect.getmembers(module, inspect.iscoroutinefunction):
            if function.__module__ == module.__name__:
                for option, hint in get_type_hints(function, include_extras=True).items():
                    about = [getattr(item, "description", None) or "" for item in getattr(hint, "__metadata__", ())]
                    if any("comma-separated" in text.lower() for text in about):
                        yield pytest.param(hint, id=f"{name}.{option}")


OPTIONS = list(_options())


def test_the_options_are_found():
    """Without this, a search that finds nothing would pass."""
    assert {option.id for option in OPTIONS} == {
        "get_client_details.include",
        "get_device_details.include",
        "get_network_details.include",
        "list_clients.fields",
        "list_devices.fields",
        "list_networks.fields",
        "list_vouchers.fields",
    }


@pytest.mark.parametrize("hint", OPTIONS)
def test_every_comma_separated_option_takes_a_list(hint):
    option = TypeAdapter(hint)
    assert option.validate_python(["mac", "name"]) == option.validate_python("mac,name") == "mac,name"
    for wrong in (["mac", 1], {"mac": 1}, 5):
        with pytest.raises(ValidationError):
            option.validate_python(wrong)
    assert "array" not in str(option.json_schema()), "the tool still asks for text"


async def test_a_list_reaches_the_tool_as_text():
    client = {"mac": "00:00:5e:00:53:01", "name": "tv", "ip": "192.0.2.5", "essid": "home", "signal": -50}
    answers = []
    with patch("unifi_network_mcp.tools.clients.client_manager") as manager:
        manager.get_client_details = AsyncMock(return_value=client)
        manager._connection.site = "default"
        for include in ("basic,wireless", ["basic", "wireless"]):
            answers.append(
                await server.call_tool(
                    "unifi_get_client_details",
                    {"mac_address": client["mac"], "summary": True, "include": include},
                )
            )
    assert answers[0] == answers[1] and "tv" in str(answers[0])
