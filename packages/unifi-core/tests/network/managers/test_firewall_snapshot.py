"""Fresh, all-or-error firewall snapshot collection in the Network manager."""

from __future__ import annotations

import copy
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiounifi.models.firewall_policy import FirewallPolicy
from unifi_core.exceptions import UniFiMalformedResponseError
from unifi_core.network.managers import firewall_manager as firewall_module
from unifi_core.network.managers.firewall_manager import FirewallManager
from unifi_core.targeting.model import ConsoleIdentity

CONSOLE = ConsoleIdentity(kind="mac", value="00:00:5e:00:53:01")


def _connection(cached=None):
    connection = MagicMock()
    connection.site = "default"
    connection.console_identity = CONSOLE
    connection.ensure_connected = AsyncMock(return_value=True)
    connection.get_cached = MagicMock(return_value=cached)
    connection._update_cache = MagicMock()
    connection.request = AsyncMock()
    return connection


def _policy(policy_id="fresh"):
    return {
        "_id": policy_id,
        "name": policy_id,
        "action": "ALLOW",
        "enabled": True,
        "predefined": False,
        "index": 10000,
        "source": {"zone_id": "zone-a", "matching_target": "ANY"},
        "destination": {"zone_id": "zone-b", "matching_target": "ANY"},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method_name", "path", "response", "extra_args"),
    [
        ("get_firewall_policies", "/firewall-policies", [_policy()], {"include_predefined": True}),
        ("get_firewall_zones", "/firewall/zone-matrix", [{"_id": "fresh", "name": "Internal"}], {}),
        (
            "get_firewall_groups",
            "/rest/firewallgroup",
            [{"_id": "fresh", "name": "Group", "group_type": "address-group", "group_members": []}],
            {},
        ),
        (
            "get_legacy_firewall_rules",
            "/rest/firewallrule",
            [{"_id": "fresh", "name": "Legacy", "ruleset": "LAN_IN", "rule_index": 2000}],
            {},
        ),
    ],
)
async def test_fresh_firewall_reads_bypass_cached_records(method_name, path, response, extra_args):
    connection = _connection(cached=[{"_id": "stale"}])
    connection.request.return_value = copy.deepcopy(response)
    manager = FirewallManager(connection)
    manager._add_zone_network_ids = AsyncMock()

    result = await getattr(manager, method_name)(fresh=True, **extra_args)

    connection.get_cached.assert_not_called()
    connection.request.assert_awaited_once()
    assert connection.request.await_args.args[0].path == path
    record = result[0].raw if isinstance(result[0], FirewallPolicy) else result[0]
    assert record["_id"] == "fresh"
    connection._update_cache.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method_name",
    [
        "get_firewall_policies",
        "get_firewall_zones",
        "get_firewall_groups",
        "get_legacy_firewall_rules",
    ],
)
async def test_default_firewall_reads_keep_existing_cache_behavior(method_name):
    cached = [object()]
    connection = _connection(cached=cached)
    manager = FirewallManager(connection)

    result = await getattr(manager, method_name)()

    assert result is cached
    connection.request.assert_not_called()
    connection.ensure_connected.assert_not_called()


@pytest.mark.asyncio
async def test_snapshot_aggregates_all_four_fresh_reads():
    connection = _connection()
    manager = FirewallManager(connection)
    manager.get_firewall_policies = AsyncMock(return_value=[FirewallPolicy(_policy())])
    manager.get_firewall_zones = AsyncMock(return_value=[{"_id": "zone-a", "name": "Internal", "network_ids": []}])
    manager.get_firewall_groups = AsyncMock(
        return_value=[{"_id": "group-a", "name": "Group", "group_type": "address-group", "group_members": []}]
    )
    manager.get_legacy_firewall_rules = AsyncMock(return_value=[])

    snapshot = await manager.get_firewall_snapshot()

    manager.get_firewall_policies.assert_awaited_once_with(include_predefined=True, fresh=True)
    manager.get_firewall_zones.assert_awaited_once_with(fresh=True)
    manager.get_firewall_groups.assert_awaited_once_with(fresh=True)
    manager.get_legacy_firewall_rules.assert_awaited_once_with(fresh=True)
    assert snapshot.engine == "zone-based"
    assert snapshot.console == CONSOLE
    assert snapshot.counts.model_dump() == {
        "policies": 1,
        "zones": 1,
        "firewall_groups": 1,
        "legacy_rules": 0,
    }


@pytest.mark.asyncio
async def test_snapshot_propagates_a_required_read_failure_without_partial_success():
    connection = _connection()
    manager = FirewallManager(connection)
    manager.get_firewall_policies = AsyncMock(return_value=[])
    manager.get_firewall_zones = AsyncMock(return_value=[])
    manager.get_firewall_groups = AsyncMock(side_effect=RuntimeError("unavailable"))
    manager.get_legacy_firewall_rules = AsyncMock(return_value=[])

    with pytest.raises(RuntimeError, match="unavailable"):
        await manager.get_firewall_snapshot()


@pytest.mark.asyncio
async def test_a_fresh_zone_read_also_reads_zone_membership_fresh():
    connection = _connection(cached=[{"_id": "zone-a", "network_ids": ["stale"]}])
    connection.request.side_effect = [
        [{"_id": "zone-a", "name": "Internal", "data": []}],
        [{"_id": "zone-a", "name": "Internal", "network_ids": ["net-1"]}],
    ]

    zones = await FirewallManager(connection).get_firewall_zones(fresh=True)

    assert [call.args[0].path for call in connection.request.await_args_list] == [
        "/firewall/zone-matrix",
        "/firewall/zone",
    ]
    connection.get_cached.assert_not_called()
    assert zones == [{"_id": "zone-a", "name": "Internal", "network_ids": ["net-1"]}]


@pytest.mark.asyncio
async def test_an_unreadable_zone_reply_fails_instead_of_listing_no_zones():
    connection = _connection()
    connection.request.return_value = {"error": "not a zone list"}

    with pytest.raises(UniFiMalformedResponseError):
        await FirewallManager(connection).get_firewall_zones(fresh=True)


@pytest.mark.asyncio
async def test_a_snapshot_fails_when_zone_membership_cannot_be_read():
    connection = _connection()
    manager = FirewallManager(connection)
    manager.get_firewall_policies = AsyncMock(return_value=[FirewallPolicy(_policy())])
    manager.get_firewall_groups = AsyncMock(return_value=[])
    manager.get_legacy_firewall_rules = AsyncMock(return_value=[])
    connection.request.side_effect = [
        [{"_id": "zone-a", "name": "Internal"}],
        RuntimeError("membership unavailable"),
    ]

    with pytest.raises(ValueError, match="without a known membership: zone-a"):
        await manager.get_firewall_snapshot()


@pytest.mark.asyncio
async def test_a_snapshot_asks_the_console_who_it_is_when_none_was_recorded(monkeypatch):
    connection = _connection()
    connection.console_identity = None
    connection.host, connection.port, connection.verify_ssl, connection.ssl_fingerprint = "192.0.2.1", 443, True, None
    reported = ConsoleIdentity(kind="controller", value="0c0e3a47-1b2c-4d5e-8f90-123456789abc")
    read = AsyncMock(return_value=reported)
    monkeypatch.setattr(firewall_module, "read_console_identity", read)
    manager = FirewallManager(connection)
    for name in ("get_firewall_policies", "get_firewall_zones", "get_firewall_groups", "get_legacy_firewall_rules"):
        setattr(manager, name, AsyncMock(return_value=[]))

    snapshot = await manager.get_firewall_snapshot()

    read.assert_awaited_once_with("192.0.2.1", 443, verify_ssl=True, ssl_fingerprint=None)
    assert snapshot.console == reported
