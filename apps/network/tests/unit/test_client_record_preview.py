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
        ("update_client", {"note": "On the wall mount"}, True, "creates"),
        ("update_client", {"note": "On the wall mount"}, False, None),
        ("update_client", {"name": "", "note": ""}, True, None),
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
        ("set_client_ip_settings", {"virtual_network_override_id": "lan"}, True, "creates"),
        ("set_client_ip_settings", {"virtual_network_override_id": "lan", "use_fixedip": True}, True, "refused"),
        ("set_client_ip_settings", {"virtual_network_override_enabled": False}, True, None),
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
    manager.resolve_client_network = AsyncMock(return_value=LAN)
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


def _manager(**record):
    manager = MagicMock()
    manager.get_client_details = AsyncMock(return_value=SimpleNamespace(raw={"_id": "u1", "mac": MAC, **record}))
    manager.lacks_user_record = AsyncMock(return_value=False)
    manager.update_client = AsyncMock(return_value={"note": "changed since the preview"})
    return manager


@pytest.mark.asyncio
async def test_an_update_shows_and_returns_the_old_values_of_the_given_fields():
    clients = importlib.import_module("unifi_network_mcp.tools.clients")
    manager = _manager(name="printer", note="old")

    with patch.object(clients, "client_manager", manager):
        preview = await clients.update_client(mac_address=MAC, note="new")
        manager.update_client.assert_not_awaited()
        done = await clients.update_client(mac_address=MAC, note="new", confirm=True)
        nothing = await clients.update_client(mac_address=MAC, confirm=True)
        too_long = await clients.update_client(mac_address=MAC, note="x" * 1001)

    assert preview["preview"] == {"current": {"note": "old"}, "proposed": {"note": "new"}}
    assert done["success"] is True and done["previous"] == {"note": "changed since the preview"}
    manager.update_client.assert_awaited_once_with(MAC, note="new", create_if_missing=False)
    assert nothing["success"] is False
    assert too_long["success"] is False and "at most 1000" in too_long["error"]


@pytest.mark.asyncio
async def test_the_old_rename_tool_still_works_and_names_its_replacement():
    clients = importlib.import_module("unifi_network_mcp.tools.clients")
    manager = _manager(name="printer")

    with patch.object(clients, "client_manager", manager):
        answers = [await clients.rename_client(mac_address=MAC, name="tv", confirm=sure) for sure in (False, True)]
        manager.update_client.side_effect = RuntimeError("down")
        answers.append(await clients.rename_client(mac_address=MAC, name="tv", confirm=True))

    assert [answer["success"] for answer in answers] == [True, True, False]
    assert all("unifi_update_client" in answer["deprecated"] for answer in answers)
    manager.update_client.assert_awaited_with(MAC, name="tv", create_if_missing=False)
