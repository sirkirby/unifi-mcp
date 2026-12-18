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
        ("rename_client", {"name": "printer"}, True, "creates"),
        ("rename_client", {"name": "printer"}, False, None),
        # Without a record there is no name to clear, so nothing is written.
        ("rename_client", {"name": ""}, True, None),
        ("set_client_ip_settings", {"fixed_ip": "10.0.0.50"}, True, "creates"),
        ("set_client_ip_settings", {"fixed_ip": "10.0.0.50"}, False, None),
        ("set_client_ip_settings", {"use_fixedip": True, "fixed_ip": "10.0.0.50"}, True, "creates"),
        (
            "set_client_ip_settings",
            {"fixed_ip": "10.0.0.50", "local_dns_record_enabled": True, "local_dns_record": "printer.example"},
            True,
            "creates",
        ),
        # The controller refuses a DNS record without a fixed IP, which such a client cannot have yet.
        ("set_client_ip_settings", {"local_dns_record": "printer.example"}, True, "refused"),
        ("set_client_ip_settings", {"local_dns_record_enabled": True}, True, "refused"),
        # Like core, an empty hostname still turns the DNS record on.
        ("set_client_ip_settings", {"local_dns_record": ""}, True, "refused"),
        ("set_client_ip_settings", {"use_fixedip": True}, True, "refused"),
        # Like core, a fixed_ip given alone turns the reservation on, even an empty one.
        ("set_client_ip_settings", {"fixed_ip": ""}, True, "refused"),
        ("set_client_ip_settings", {"local_dns_record": "printer.example"}, False, None),
        # Nothing is saved for this client, so turning settings off writes nothing.
        ("set_client_ip_settings", {"use_fixedip": False}, True, None),
        ("set_client_ip_settings", {"use_fixedip": False, "fixed_ip": "10.0.0.50"}, True, None),
        ("set_client_ip_settings", {"local_dns_record_enabled": False}, True, None),
        # Core refuses releasing with a DNS record on first; the releasing warning already says so.
        ("set_client_ip_settings", {"use_fixedip": False, "local_dns_record_enabled": True}, True, None),
    ],
)
async def test_the_preview_says_what_confirming_does_for_a_client_without_a_record(tool, kwargs, lacks, warned):
    clients = importlib.import_module("unifi_network_mcp.tools.clients")
    manager = MagicMock()
    manager.get_client_details = AsyncMock(return_value=SimpleNamespace(raw={"_id": "u1", "mac": MAC}))
    manager.resolve_fixed_ip_network = AsyncMock(return_value=LAN)
    manager.lacks_user_record = AsyncMock(return_value=lacks)

    with patch.object(clients, "client_manager", manager):
        result = await getattr(clients, tool)(mac_address=MAC, **kwargs)

    assert result["requires_confirmation"] is True
    record_warnings = [w for w in result.get("warnings") or [] if "no saved record" in w]
    if warned is None:
        assert record_warnings == []
    else:
        assert len(record_warnings) == 1
        assert ("confirming creates one" in record_warnings[0]) is (warned == "creates")
        assert ("will be refused" in record_warnings[0]) is (warned == "refused")
