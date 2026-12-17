"""Previews for a client the controller keeps no saved record for."""

import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

MAC = "aa:bb:cc:dd:ee:ff"
LAN = {"network_id": "lan", "name": "LAN", "subnet": "10.0.0.0/24"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "kwargs", "lacks", "warned"),
    [
        ("rename_client", {"name": "printer"}, True, True),
        ("rename_client", {"name": "printer"}, False, False),
        ("set_client_ip_settings", {"fixed_ip": "10.0.0.50"}, True, True),
        ("set_client_ip_settings", {"fixed_ip": "10.0.0.50"}, False, False),
        ("set_client_ip_settings", {"local_dns_record": "printer.example"}, True, True),
        # Nothing is saved for this client, so turning settings off writes nothing.
        ("set_client_ip_settings", {"use_fixedip": False}, True, False),
        ("set_client_ip_settings", {"use_fixedip": False, "fixed_ip": "10.0.0.50"}, True, False),
        # Like core, an empty hostname still turns the DNS record on.
        ("set_client_ip_settings", {"local_dns_record": ""}, True, True),
    ],
)
async def test_the_preview_says_when_confirming_creates_the_record(tool, kwargs, lacks, warned):
    clients = importlib.import_module("unifi_network_mcp.tools.clients")
    manager = MagicMock()
    manager.get_client_details = AsyncMock(return_value=SimpleNamespace(raw={"_id": "u1", "mac": MAC}))
    manager.resolve_fixed_ip_network = AsyncMock(return_value=LAN)
    manager.lacks_user_record = AsyncMock(return_value=lacks)

    with patch.object(clients, "client_manager", manager):
        result = await getattr(clients, tool)(mac_address=MAC, **kwargs)

    assert result["requires_confirmation"] is True
    assert any("no saved record" in w for w in result.get("warnings", [])) is warned
