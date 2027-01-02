"""The virtual network override and ``create_if_missing``, from the tool call to what the console receives."""

import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiounifi.errors import AiounifiException

from unifi_core.network.managers.client_manager import ClientManager

MAC = "aa:bb:cc:dd:ee:ff"
NETWORKS = [
    {"_id": "lan", "name": "LAN", "purpose": "corporate", "ip_subnet": "10.0.0.1/24"},
    {"_id": "iot", "name": "IoT", "purpose": "corporate", "ip_subnet": "10.20.0.1/24"},
    {"_id": "guest", "name": "Visitors", "purpose": "guest", "ip_subnet": "10.30.0.1/24"},
]
ON_LAN = {"_id": "u1", "mac": MAC, "name": "tv", "noted": True, "is_wired": False, "last_connection_network_id": "lan"}
OVERRIDE_ON_IOT = {"virtual_network_override_enabled": True, "virtual_network_override_id": "iot"}


class Console:
    """One client's saved record (or none), and every write the console receives."""

    def __init__(self, record: dict | None):
        self.record = dict(record) if record else None
        self.writes: list[tuple[str, str, dict]] = []

    async def request(self, req):
        if req.method != "get":
            self.writes.append((req.method, req.path, dict(req.data)))
            self.record = {"_id": "created", **(self.record or {}), **req.data}
            return [self.record]
        if req.path == "/rest/networkconf":
            return NETWORKS
        if req.path == "/stat/sta":
            return []
        if req.path.startswith("/stat/user/") and self.record is None:
            raise AiounifiException({"meta": {"rc": "error", "msg": "api.err.UnknownUser"}, "data": []})
        return [self.record] if self.record else []


@pytest.fixture
def tools(monkeypatch):
    clients = importlib.import_module("unifi_network_mcp.tools.clients")

    def connect(record: dict | None) -> tuple[SimpleNamespace, Console]:
        console = Console(record)
        conn = MagicMock(site="default", has_api_key=False)
        conn.get_cached.return_value = None
        conn.ensure_connected = AsyncMock(return_value=True)
        conn.refresh_handler = AsyncMock(return_value=True)
        conn.controller.clients.values.return_value = []
        conn.controller.clients_all.values.return_value = []
        conn.request = AsyncMock(side_effect=console.request)
        monkeypatch.setattr(clients, "client_manager", ClientManager(conn, readback_sleep=AsyncMock()))
        return clients, console

    return connect


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "asked", [OVERRIDE_ON_IOT, {"virtual_network_override_id": "iot"}], ids=["enabled", "network-alone"]
)
async def test_an_override_is_previewed_by_name_then_saved(tools, asked):
    clients, console = tools(ON_LAN)

    preview = await clients.set_client_ip_settings(mac_address=MAC, **asked)

    assert preview["preview"] == {
        "current": {
            "virtual_network_override_enabled": False,
            "virtual_network_override_id": None,
            "virtual_network_override": None,
        },
        "proposed": {**OVERRIDE_ON_IOT, "virtual_network_override": {"name": "IoT"}},
    }
    assert "warnings" not in preview
    assert console.writes == []

    done = await clients.set_client_ip_settings(mac_address=MAC, **asked, confirm=True)

    assert done["success"] is True and done["settings"] == asked
    assert console.writes == [("put", "/rest/user/u1", OVERRIDE_ON_IOT)]


@pytest.mark.asyncio
async def test_an_override_can_be_turned_off(tools):
    clients, console = tools({**ON_LAN, **OVERRIDE_ON_IOT})

    preview = await clients.set_client_ip_settings(mac_address=MAC, virtual_network_override_enabled=False)
    await clients.set_client_ip_settings(mac_address=MAC, virtual_network_override_enabled=False, confirm=True)

    assert preview["preview"]["current"] == {"virtual_network_override_enabled": True}
    assert preview["preview"]["proposed"] == {"virtual_network_override_enabled": False}
    assert console.writes == [("put", "/rest/user/u1", {"virtual_network_override_enabled": False})]


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm", [False, True], ids=["preview", "confirm"])
@pytest.mark.parametrize(
    ("record", "asked", "reason"),
    [
        ({}, {"virtual_network_override_enabled": True}, "network id is required"),
        ({}, {"virtual_network_override_id": "gone"}, "No network with id gone"),
        ({}, {"virtual_network_override_id": "guest"}, "not a corporate network"),
        ({"use_fixedip": True, "fixed_ip": "10.0.0.5"}, {"virtual_network_override_id": "iot"}, "not in network 'IoT'"),
        ({}, {"virtual_network_override_id": "iot", "fixed_ip": "10.0.0.5"}, "not in network 'IoT'"),
        (
            {},
            {"virtual_network_override_id": "iot", "fixed_ip": "10.0.0.5", "network_id": "lan"},
            "must match the virtual network override",
        ),
    ],
    ids=["no-network", "unknown", "guest", "saved-fixed-ip-elsewhere", "new-fixed-ip-elsewhere", "two-networks"],
)
async def test_the_preview_refuses_an_override_that_confirming_would_refuse(tools, record, asked, reason, confirm):
    clients, console = tools({**ON_LAN, **record})

    result = await clients.set_client_ip_settings(mac_address=MAC, **asked, confirm=confirm)

    assert result["success"] is False and reason in result["error"]
    assert console.writes == []


@pytest.mark.asyncio
async def test_a_saved_fixed_ip_can_be_released_in_the_same_call(tools):
    clients, console = tools({**ON_LAN, "use_fixedip": True, "fixed_ip": "10.0.0.5"})
    asked = {"virtual_network_override_id": "iot", "use_fixedip": False}

    assert (await clients.set_client_ip_settings(mac_address=MAC, **asked))["requires_confirmation"] is True
    assert (await clients.set_client_ip_settings(mac_address=MAC, **asked, confirm=True))["success"] is True

    assert console.writes == [("put", "/rest/user/u1", {"use_fixedip": False, "fixed_ip": "", **OVERRIDE_ON_IOT})]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("record", "asked", "warning"),
    [
        # The client is on LAN now, but moves to IoT when it reconnects.
        ({}, {"fixed_ip": "10.20.0.50", "virtual_network_override_id": "iot"}, None),
        (OVERRIDE_ON_IOT, {"fixed_ip": "10.20.0.50"}, None),
        (OVERRIDE_ON_IOT, {"fixed_ip": "10.0.0.50"}, "override places it in"),
        # Where it goes without the override is its SSID's network, which the record does not say.
        (OVERRIDE_ON_IOT, {"fixed_ip": "10.20.0.50", "virtual_network_override_enabled": False}, None),
        # A wired client stays in its port's network whatever the override says.
        ({**OVERRIDE_ON_IOT, "is_wired": True}, {"fixed_ip": "10.20.0.50"}, "last connected to"),
        ({**OVERRIDE_ON_IOT, "virtual_network_override_enabled": False}, {"fixed_ip": "10.20.0.50"}, "last connected"),
    ],
    ids=["new-override", "saved-override", "outside-override", "turned-off", "wired", "disabled-override"],
)
async def test_the_fixed_ip_warning_follows_the_override_of_a_wifi_client(tools, record, asked, warning):
    clients, _ = tools({**ON_LAN, **record})

    warnings = (await clients.set_client_ip_settings(mac_address=MAC, **asked)).get("warnings", [])

    if warning is None:
        assert warnings == []
    else:
        assert len(warnings) == 1 and warning in warnings[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(("wired", "warned"), [(True, True), (False, False)])
async def test_the_preview_says_a_wired_client_ignores_the_override(tools, wired, warned):
    clients, _ = tools({**ON_LAN, "is_wired": wired})

    preview = await clients.set_client_ip_settings(mac_address=MAC, virtual_network_override_id="iot")

    assert any("switch port" in warning for warning in preview.get("warnings", [])) is warned


@pytest.mark.asyncio
async def test_an_unknown_client_is_created_only_when_asked(tools):
    clients, console = tools(None)

    for confirm in (False, True):
        refused = await clients.update_client(mac_address=MAC, name="tv", confirm=confirm)
        assert refused["success"] is False and "not found" in refused["error"].lower()

    preview = await clients.update_client(mac_address=MAC, name="tv", create_if_missing=True)
    assert preview["action"] == "create" and preview["preview"] == {"will_create": {"mac": MAC, "name": "tv"}}
    assert len(preview["warnings"]) == 1 and "never seen" in preview["warnings"][0]
    assert console.writes == []

    done = await clients.update_client(mac_address=MAC, name="tv", create_if_missing=True, confirm=True)
    assert done["success"] is True and "Created client" in done["message"]
    assert console.writes == [("post", "/rest/user", {"mac": MAC, "noted": True, "name": "tv"})]


@pytest.mark.asyncio
@pytest.mark.parametrize("confirm", [False, True], ids=["preview", "confirm"])
@pytest.mark.parametrize(
    ("mac", "asked", "reason"),
    [(MAC, {"note": "attic"}, "name is required"), ("not-a-mac", {"name": "tv"}, "not valid")],
)
async def test_a_client_to_create_needs_a_name_and_a_valid_mac(tools, mac, asked, reason, confirm):
    clients, console = tools(None)

    result = await clients.update_client(mac_address=mac, **asked, create_if_missing=True, confirm=confirm)

    assert result["success"] is False and reason in result["error"]
    assert console.writes == []


@pytest.mark.asyncio
async def test_create_if_missing_only_updates_a_known_client(tools):
    clients, console = tools(ON_LAN)

    preview = await clients.update_client(mac_address=MAC, name="tv 2", create_if_missing=True)
    done = await clients.update_client(mac_address=MAC, name="tv 2", create_if_missing=True, confirm=True)

    assert preview["action"] == "update"
    assert done["previous"] == {"name": "tv"} and "Updated name" in done["message"]
    assert console.writes == [("put", "/rest/user/u1", {"name": "tv 2"})]
