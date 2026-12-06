"""Strict unreadable-response and TTL cache-protection tests for Network managers.

Verifies that unreadable controller replies and failed collection refreshes raise
``UniFiMalformedResponseError`` instead of silently returning ``[]`` or poisoning
TTL caches across the core Network managers.
"""

from __future__ import annotations

import copy
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from unifi_core.exceptions import UniFiMalformedResponseError, UniFiNotFoundError
from unifi_core.network.managers._responses import extract_list_response
from unifi_core.network.managers.acl_manager import AclManager
from unifi_core.network.managers.content_filter_manager import ContentFilterManager
from unifi_core.network.managers.device_manager import DeviceManager
from unifi_core.network.managers.firewall_manager import FirewallManager
from unifi_core.network.managers.network_manager import NetworkManager
from unifi_core.network.managers.routing_manager import RoutingManager
from unifi_core.network.managers.switch_manager import SwitchManager
from unifi_core.network.managers.traffic_route_manager import TrafficRouteManager

UNREADABLE_PAYLOADS: list[Any] = [
    None,
    {},
    {"meta": {"rc": "ok"}},
    {"data": None},
    {"data": "invalid"},
    {"data": {}},
    ["not_a_dict"],
    [{"_id": "ok"}, "not_a_dict"],
    {"data": ["not_a_dict"]},
    42,
    "<html>login</html>",
]

UNREADABLE_IDS: list[str] = [
    "none",
    "empty_dict",
    "meta_without_data",
    "data_none",
    "data_string",
    "data_dict",
    "list_non_dict",
    "list_mixed_non_dict",
    "wrapped_list_non_dict",
    "int_payload",
    "html_string",
]


def _make_cached_connection(*, with_generations: bool = True) -> tuple[MagicMock, dict[str, Any]]:
    """Build a mock ConnectionManager backed by an observable in-memory cache."""
    cache: dict[str, Any] = {}
    generations: dict[str, int] = {}

    conn = MagicMock()
    conn.site = "default"
    conn.has_api_key = False
    conn.ensure_connected = AsyncMock(return_value=True)
    conn.request = AsyncMock()
    conn.refresh_handler = AsyncMock(return_value=True)
    conn.controller = MagicMock()
    conn.controller.devices = MagicMock()
    conn.controller.devices.values = MagicMock(return_value=[])

    def get_cached(key: str) -> Any:
        return cache.get(key)

    def update_cache(key: str, data: Any, timeout: int | None = None) -> None:
        cache[key] = data

    def invalidate_cache(prefix: str | None = None) -> None:
        if prefix is None:
            cache.clear()
            return
        for key in [k for k in cache if k.startswith(prefix)]:
            del cache[key]
        generations[prefix] = generations.get(prefix, 0) + 1

    conn.get_cached = MagicMock(side_effect=get_cached)
    conn._update_cache = MagicMock(side_effect=update_cache)
    conn._invalidate_cache = MagicMock(side_effect=invalidate_cache)

    if with_generations:
        conn._get_cache_generation = MagicMock(side_effect=lambda key: generations.get(key, 0))

        def update_cache_if_current(key: str, data: Any, generation: int, timeout: int | None = None) -> None:
            if generations.get(key, 0) == generation:
                cache[key] = data

        conn._update_cache_if_current = MagicMock(side_effect=update_cache_if_current)
    else:
        conn._get_cache_generation = None
        conn._update_cache_if_current = None

    return conn, cache


# ---------------------------------------------------------------------------
# extract_list_response helper
# ---------------------------------------------------------------------------


class TestExtractListResponse:
    """100% line and branch coverage for ``extract_list_response``."""

    def test_accepts_direct_list_of_dicts(self) -> None:
        payload = [{"_id": "1", "name": "One"}, {"_id": "2", "name": "Two"}]
        result = extract_list_response(copy.deepcopy(payload), resource="items")
        assert result == payload

    def test_accepts_wrapped_data_envelope(self) -> None:
        items = [{"_id": "1", "name": "One"}]
        result = extract_list_response({"meta": {"rc": "ok"}, "data": copy.deepcopy(items)}, resource="items")
        assert result == items

    @pytest.mark.parametrize(
        "payload",
        [[], {"data": []}, {"meta": {"rc": "ok"}, "data": []}],
        ids=["empty_list", "wrapped_empty", "meta_wrapped_empty"],
    )
    def test_accepts_legitimate_empty_list(self, payload: Any) -> None:
        assert extract_list_response(payload, resource="items") == []

    def test_rejects_none_with_null_message(self) -> None:
        with pytest.raises(
            UniFiMalformedResponseError,
            match=r"Controller returned an unreadable port profiles response \(null\)\.",
        ):
            extract_list_response(None, resource="port profiles")

    @pytest.mark.parametrize(
        "payload",
        [p for p in UNREADABLE_PAYLOADS if p is not None],
        ids=[i for p, i in zip(UNREADABLE_PAYLOADS, UNREADABLE_IDS) if p is not None],
    )
    def test_rejects_unreadable_non_null_payloads_without_leaking_body(self, payload: Any) -> None:
        with pytest.raises(UniFiMalformedResponseError) as exc_info:
            extract_list_response(payload, resource="firewall policies")
        message = str(exc_info.value)
        assert message == "Controller returned an unreadable firewall policies response."
        assert "<html>" not in message
        assert "not_a_dict" not in message


# ---------------------------------------------------------------------------
# SwitchManager
# ---------------------------------------------------------------------------


class TestSwitchManagerUnreadableResponses:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [[{"_id": "pp1", "name": "All"}], {"data": [{"_id": "pp1", "name": "All"}]}],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_port_profiles_valid_and_cached(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = SwitchManager(conn)

        result = await manager.get_port_profiles()
        assert result == [{"_id": "pp1", "name": "All"}]
        assert cache["port_profiles_default"] == [{"_id": "pp1", "name": "All"}]

        # Warm cache hit avoids re-requesting the controller
        conn.request.return_value = None
        assert await manager.get_port_profiles() == [{"_id": "pp1", "name": "All"}]
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_get_port_profiles_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = SwitchManager(conn)

        assert await manager.get_port_profiles() == []
        assert cache["port_profiles_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_port_profiles_rejects_unreadable_without_caching(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = SwitchManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_port_profiles()

        assert "port_profiles_default" not in cache
        conn._update_cache.assert_not_called()

        # Subsequent valid response populates cache cleanly
        conn.request.return_value = [{"_id": "pp1", "name": "Recovered"}]
        assert await manager.get_port_profiles() == [{"_id": "pp1", "name": "Recovered"}]
        assert cache["port_profiles_default"] == [{"_id": "pp1", "name": "Recovered"}]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [[{"_id": "pp1", "name": "All"}], {"data": [{"_id": "pp1", "name": "All"}]}],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_port_profile_by_id_valid(self, payload: Any) -> None:
        conn, _ = _make_cached_connection()
        conn.request.return_value = payload
        manager = SwitchManager(conn)

        assert await manager.get_port_profile_by_id("pp1") == {"_id": "pp1", "name": "All"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_get_port_profile_by_id_empty_raises_not_found(self, payload: Any) -> None:
        conn, _ = _make_cached_connection()
        conn.request.return_value = payload
        manager = SwitchManager(conn)

        with pytest.raises(UniFiNotFoundError):
            await manager.get_port_profile_by_id("missing")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_port_profile_by_id_unreadable_raises_malformed(self, payload: Any) -> None:
        conn, _ = _make_cached_connection()
        conn.request.return_value = payload
        manager = SwitchManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_port_profile_by_id("pp1")


# ---------------------------------------------------------------------------
# FirewallManager
# ---------------------------------------------------------------------------


class TestFirewallManagerUnreadableResponses:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("include_predefined", [False, True])
    @pytest.mark.parametrize(
        "payload",
        [
            [{"_id": "p1", "name": "User", "predefined": False}, {"_id": "p2", "name": "Sys", "predefined": True}],
            {
                "data": [
                    {"_id": "p1", "name": "User", "predefined": False},
                    {"_id": "p2", "name": "Sys", "predefined": True},
                ]
            },
        ],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_firewall_policies_valid_and_warm_cache(self, payload: Any, include_predefined: bool) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = copy.deepcopy(payload)
        manager = FirewallManager(conn)

        policies = await manager.get_firewall_policies(include_predefined=include_predefined)
        expected_ids = ["p1", "p2"] if include_predefined else ["p1"]
        assert [p.id for p in policies] == expected_ids
        cache_key = f"firewall_policies_{include_predefined}_default"
        assert [p.id for p in cache[cache_key]] == expected_ids

        # Warm cache hit
        conn.request.return_value = None
        cached_policies = await manager.get_firewall_policies(include_predefined=include_predefined)
        assert [p.id for p in cached_policies] == expected_ids
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_get_firewall_policies_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = FirewallManager(conn)

        assert await manager.get_firewall_policies() == []
        assert cache["firewall_policies_False_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_firewall_policies_rejects_unreadable_without_caching(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = FirewallManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_firewall_policies()

        assert "firewall_policies_False_default" not in cache
        conn._update_cache.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("with_generations", [True, False])
    @pytest.mark.parametrize(
        "payload",
        [[{"_id": "tr1", "enabled": True}], {"data": [{"_id": "tr1", "enabled": True}]}],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_traffic_routes_valid_and_warm_cache(self, payload: Any, with_generations: bool) -> None:
        conn, cache = _make_cached_connection(with_generations=with_generations)
        conn.request.return_value = copy.deepcopy(payload)
        manager = FirewallManager(conn)

        routes = await manager.get_traffic_routes()
        assert len(routes) == 1
        assert routes[0].id == "tr1"
        assert len(cache["legacy_traffic_routes_default"]) == 1

        conn.request.return_value = None
        assert len(await manager.get_traffic_routes()) == 1
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_get_traffic_routes_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = FirewallManager(conn)

        assert await manager.get_traffic_routes() == []
        assert cache["legacy_traffic_routes_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_traffic_routes_rejects_unreadable_without_caching(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = FirewallManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_traffic_routes()

        assert "legacy_traffic_routes_default" not in cache
        conn._update_cache.assert_not_called()
        conn._update_cache_if_current.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [[{"_id": "pf1", "name": "Web"}], {"data": [{"_id": "pf1", "name": "Web"}]}],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_port_forwards_valid_and_warm_cache(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = copy.deepcopy(payload)
        manager = FirewallManager(conn)

        rules = await manager.get_port_forwards()
        assert len(rules) == 1
        assert rules[0].id == "pf1"
        assert len(cache["port_forwards_default"]) == 1

        conn.request.return_value = None
        assert len(await manager.get_port_forwards()) == 1
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_get_port_forwards_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = FirewallManager(conn)

        assert await manager.get_port_forwards() == []
        assert cache["port_forwards_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_port_forwards_rejects_unreadable_without_caching(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = FirewallManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_port_forwards()

        assert "port_forwards_default" not in cache
        conn._update_cache.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            [{"_id": "z1", "name": "Internal", "data": {"matrix": 1}}],
            {"data": [{"_id": "z1", "name": "Internal", "data": {"matrix": 1}}]},
        ],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_firewall_zones_valid_strips_matrix_and_warms_cache(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.side_effect = [
            copy.deepcopy(payload),
            [{"_id": "z1", "name": "Internal", "network_ids": ["net-1"]}],
        ]
        manager = FirewallManager(conn)

        zones = await manager.get_firewall_zones()
        assert zones == [{"_id": "z1", "name": "Internal", "network_ids": ["net-1"]}]
        assert cache["firewall_zones_default"] == zones
        assert cache["firewall_zones_full_default"] == [{"_id": "z1", "name": "Internal", "network_ids": ["net-1"]}]

        # Warm cache hit
        conn.request.side_effect = [None]
        assert await manager.get_firewall_zones() == zones
        assert conn.request.await_count == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_get_firewall_zones_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.side_effect = [payload, []]
        manager = FirewallManager(conn)

        assert await manager.get_firewall_zones() == []
        assert cache["firewall_zones_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_firewall_zones_rejects_unreadable_primary_without_caching(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = FirewallManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_firewall_zones()

        assert "firewall_zones_default" not in cache
        conn._update_cache.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [[{"_id": "z1", "name": "Internal"}], {"data": [{"_id": "z1", "name": "Internal"}]}],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_firewall_zones_valid_fallback(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.side_effect = [RuntimeError("404 from /firewall/zone-matrix"), copy.deepcopy(payload)]
        manager = FirewallManager(conn)

        zones = await manager.get_firewall_zones()
        assert zones == [{"_id": "z1", "name": "Internal"}]
        assert cache["firewall_zones_default"] == zones

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_firewall_zones_rejects_unreadable_fallback_without_caching(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.side_effect = [RuntimeError("404 from /firewall/zone-matrix"), payload]
        manager = FirewallManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_firewall_zones()

        assert "firewall_zones_default" not in cache
        conn._update_cache.assert_not_called()

    @pytest.mark.asyncio
    async def test_get_firewall_zones_unreadable_full_membership_does_not_poison_full_cache(self) -> None:
        conn, cache = _make_cached_connection()
        conn.request.side_effect = [
            [{"_id": "z1", "name": "Internal", "data": {"matrix": 1}}],
            {"meta": {"rc": "ok"}},
        ]
        manager = FirewallManager(conn)

        zones = await manager.get_firewall_zones()
        assert zones == [{"_id": "z1", "name": "Internal"}]
        assert "firewall_zones_full_default" not in cache

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            [{"_id": "z1", "name": "Internal", "network_ids": ["net-1"]}],
            {"data": [{"_id": "z1", "name": "Internal", "network_ids": ["net-1"]}]},
        ],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_v2_zones_full_valid_and_warm_cache(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = copy.deepcopy(payload)
        manager = FirewallManager(conn)

        zones = await manager._get_v2_zones_full()
        assert zones == [{"_id": "z1", "name": "Internal", "network_ids": ["net-1"]}]
        assert cache["firewall_zones_full_default"] == zones

        conn.request.return_value = None
        assert await manager._get_v2_zones_full() == zones
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_v2_zones_full_rejects_unreadable_without_caching(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = FirewallManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager._get_v2_zones_full()

        assert "firewall_zones_full_default" not in cache
        conn._update_cache.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [[{"_id": "r1", "name": "Rule 1"}], {"data": [{"_id": "r1", "name": "Rule 1"}]}],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_legacy_firewall_rules_valid_and_warm_cache(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = copy.deepcopy(payload)
        manager = FirewallManager(conn)

        result = await manager.get_legacy_firewall_rules()
        assert result == [{"_id": "r1", "name": "Rule 1"}]
        assert cache["legacy_firewall_rules_default"] == result

        conn.request.return_value = None
        assert await manager.get_legacy_firewall_rules() == result
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_get_legacy_firewall_rules_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = FirewallManager(conn)

        assert await manager.get_legacy_firewall_rules() == []
        assert cache["legacy_firewall_rules_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_legacy_firewall_rules_rejects_unreadable_without_caching(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = FirewallManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_legacy_firewall_rules()

        assert "legacy_firewall_rules_default" not in cache
        conn._update_cache.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [[{"_id": "g1", "name": "Servers"}], {"data": [{"_id": "g1", "name": "Servers"}]}],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_firewall_groups_valid_and_warm_cache(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = copy.deepcopy(payload)
        manager = FirewallManager(conn)

        result = await manager.get_firewall_groups()
        assert result == [{"_id": "g1", "name": "Servers"}]
        assert cache["firewall_groups_default"] == result

        conn.request.return_value = None
        assert await manager.get_firewall_groups() == result
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_get_firewall_groups_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = FirewallManager(conn)

        assert await manager.get_firewall_groups() == []
        assert cache["firewall_groups_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_firewall_groups_rejects_unreadable_without_caching(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = FirewallManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_firewall_groups()

        assert "firewall_groups_default" not in cache
        conn._update_cache.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [[{"_id": "g1", "name": "Servers"}], {"data": [{"_id": "g1", "name": "Servers"}]}],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_firewall_group_by_id_valid(self, payload: Any) -> None:
        conn, _ = _make_cached_connection()
        conn.request.return_value = copy.deepcopy(payload)
        manager = FirewallManager(conn)

        assert await manager.get_firewall_group_by_id("g1") == {"_id": "g1", "name": "Servers"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_get_firewall_group_by_id_legitimate_empty_returns_none(self, payload: Any) -> None:
        conn, _ = _make_cached_connection()
        conn.request.return_value = payload
        manager = FirewallManager(conn)

        assert await manager.get_firewall_group_by_id("missing") is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_firewall_group_by_id_rejects_unreadable(self, payload: Any) -> None:
        conn, _ = _make_cached_connection()
        conn.request.return_value = payload
        manager = FirewallManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_firewall_group_by_id("g1")


# ---------------------------------------------------------------------------
# DeviceManager
# ---------------------------------------------------------------------------


class TestDeviceManagerUnreadableResponses:
    @pytest.mark.asyncio
    async def test_get_devices_raises_on_failed_refresh_cold_and_stale_controller(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        conn, cache = _make_cached_connection()
        stale_device = MagicMock(name="stale_ap")
        conn.controller.devices.values.return_value = [stale_device]
        conn.refresh_handler.return_value = False
        manager = DeviceManager(conn)

        with caplog.at_level(logging.ERROR, logger="unifi-network-mcp"):
            with pytest.raises(
                UniFiMalformedResponseError,
                match=r"Failed to refresh device inventory from controller\.",
            ):
                await manager.get_devices()

        conn.refresh_handler.assert_awaited_once_with("devices")
        assert "devices_default" not in cache
        conn._update_cache.assert_not_called()
        assert "UniFiMalformedResponseError" in caplog.text
        assert caplog.records
        assert all(record.exc_info is None for record in caplog.records)

        # Also verify empty controller state does not cache [] when refresh returns False
        conn.controller.devices.values.return_value = []
        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_devices()
        assert "devices_default" not in cache
        conn._update_cache.assert_not_called()

        # Subsequent successful refresh populates cache cleanly
        conn.refresh_handler.return_value = True
        conn.controller.devices.values.return_value = [stale_device]
        devices = await manager.get_devices()
        assert devices == [stale_device]
        assert cache["devices_default"] == [stale_device]

        # Warm cache hit returns cached devices even if refresh_handler would fail
        conn.refresh_handler.return_value = False
        assert await manager.get_devices() == [stale_device]
        assert conn.refresh_handler.await_count == 3

    @pytest.mark.asyncio
    async def test_get_devices_legitimate_empty_inventory_when_refresh_succeeds(self) -> None:
        conn, cache = _make_cached_connection()
        conn.refresh_handler.return_value = True
        conn.controller.devices.values.return_value = []
        manager = DeviceManager(conn)

        assert await manager.get_devices() == []
        assert cache["devices_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [[{"bssid": "02:00:00:00:00:01"}], {"data": [{"bssid": "02:00:00:00:00:01"}]}],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_list_rogue_aps_valid_and_warm_cache(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = copy.deepcopy(payload)
        manager = DeviceManager(conn)

        result = await manager.list_rogue_aps(within_hours=12)
        assert result == [{"bssid": "02:00:00:00:00:01"}]
        assert cache["rogue_aps_12_default"] == result

        conn.request.return_value = None
        assert await manager.list_rogue_aps(within_hours=12) == result
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_list_rogue_aps_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = DeviceManager(conn)

        assert await manager.list_rogue_aps() == []
        assert cache["rogue_aps_24_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_list_rogue_aps_rejects_unreadable_without_caching(
        self, payload: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = DeviceManager(conn)

        with caplog.at_level(logging.ERROR, logger="unifi-network-mcp"):
            with pytest.raises(UniFiMalformedResponseError):
                await manager.list_rogue_aps()

        assert "rogue_aps_24_default" not in cache
        conn._update_cache.assert_not_called()
        assert "UniFiMalformedResponseError" in caplog.text
        assert caplog.records
        assert all(record.exc_info is None for record in caplog.records)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [[{"channel": 36, "utilization": 12}], {"data": [{"channel": 36, "utilization": 12}]}],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_rf_scan_results_valid_and_warm_cache(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = copy.deepcopy(payload)
        manager = DeviceManager(conn)

        result = await manager.get_rf_scan_results("aa:bb:cc:dd:ee:ff")
        assert result == [{"channel": 36, "utilization": 12}]
        assert cache["rf_scan_aa:bb:cc:dd:ee:ff_default"] == result

        conn.request.return_value = None
        assert await manager.get_rf_scan_results("aa:bb:cc:dd:ee:ff") == result
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_get_rf_scan_results_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = DeviceManager(conn)

        assert await manager.get_rf_scan_results("aa:bb:cc:dd:ee:ff") == []
        assert cache["rf_scan_aa:bb:cc:dd:ee:ff_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_rf_scan_results_rejects_unreadable_without_caching_or_logging_mac(
        self, payload: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = DeviceManager(conn)
        ap_mac = "aa:bb:cc:dd:ee:ff"

        with caplog.at_level(logging.ERROR, logger="unifi-network-mcp"):
            with pytest.raises(UniFiMalformedResponseError):
                await manager.get_rf_scan_results(ap_mac)

        assert f"rf_scan_{ap_mac}_default" not in cache
        conn._update_cache.assert_not_called()
        assert ap_mac not in caplog.text
        assert "UniFiMalformedResponseError" in caplog.text
        assert caplog.records
        assert all(record.exc_info is None for record in caplog.records)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [[{"channel": 1, "band": "2g"}], {"data": [{"channel": 1, "band": "2g"}]}],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_list_available_channels_valid_and_warm_cache(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = copy.deepcopy(payload)
        manager = DeviceManager(conn)

        result = await manager.list_available_channels()
        assert result == [{"channel": 1, "band": "2g"}]
        assert cache["available_channels_default"] == result

        conn.request.return_value = None
        assert await manager.list_available_channels() == result
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_list_available_channels_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = DeviceManager(conn)

        assert await manager.list_available_channels() == []
        assert cache["available_channels_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_list_available_channels_rejects_unreadable_without_caching(
        self, payload: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = DeviceManager(conn)

        with caplog.at_level(logging.ERROR, logger="unifi-network-mcp"):
            with pytest.raises(UniFiMalformedResponseError):
                await manager.list_available_channels()

        assert "available_channels_default" not in cache
        conn._update_cache.assert_not_called()
        assert "UniFiMalformedResponseError" in caplog.text
        assert caplog.records
        assert all(record.exc_info is None for record in caplog.records)


# ---------------------------------------------------------------------------
# TrafficRouteManager
# ---------------------------------------------------------------------------


class TestTrafficRouteManagerUnreadableResponses:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("with_generations", [True, False])
    @pytest.mark.parametrize(
        "payload",
        [[{"_id": "tr1", "description": "VPN"}], {"data": [{"_id": "tr1", "description": "VPN"}]}],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_traffic_routes_valid_and_warm_cache(self, payload: Any, with_generations: bool) -> None:
        conn, cache = _make_cached_connection(with_generations=with_generations)
        conn.request.return_value = copy.deepcopy(payload)
        manager = TrafficRouteManager(conn)

        result = await manager.get_traffic_routes()
        assert result == [{"_id": "tr1", "description": "VPN"}]
        assert cache["traffic_routes_default"] == result

        conn.request.return_value = None
        assert await manager.get_traffic_routes() == result
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_get_traffic_routes_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = TrafficRouteManager(conn)

        assert await manager.get_traffic_routes() == []
        assert cache["traffic_routes_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_traffic_routes_rejects_unreadable_cold_and_warm_force_refresh(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = TrafficRouteManager(conn)

        # Cold cache stays unpopulated
        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_traffic_routes()
        assert "traffic_routes_default" not in cache
        conn._update_cache.assert_not_called()
        conn._update_cache_if_current.assert_not_called()

        # Warm cache is NOT overwritten when force_refresh receives an unreadable reply
        warm_routes = [{"_id": "tr-warm", "description": "Warm"}]
        cache["traffic_routes_default"] = copy.deepcopy(warm_routes)
        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_traffic_routes(force_refresh=True)
        assert cache["traffic_routes_default"] == warm_routes


# ---------------------------------------------------------------------------
# ContentFilterManager
# ---------------------------------------------------------------------------


class TestContentFilterManagerUnreadableResponses:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [[{"_id": "cf1", "name": "Kids"}], {"data": [{"_id": "cf1", "name": "Kids"}]}],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_content_filters_valid_and_warm_cache(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = copy.deepcopy(payload)
        manager = ContentFilterManager(conn)

        result = await manager.get_content_filters()
        assert result == [{"_id": "cf1", "name": "Kids"}]
        assert cache["content_filters_default"] == result

        conn.request.return_value = None
        assert await manager.get_content_filters() == result
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_get_content_filters_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = ContentFilterManager(conn)

        assert await manager.get_content_filters() == []
        assert cache["content_filters_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_content_filters_rejects_unreadable_without_caching(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = ContentFilterManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_content_filters()

        assert "content_filters_default" not in cache
        conn._update_cache.assert_not_called()

        # Subsequent valid response recovers cleanly
        conn.request.return_value = [{"_id": "cf1", "name": "Recovered"}]
        assert await manager.get_content_filters() == [{"_id": "cf1", "name": "Recovered"}]
        assert cache["content_filters_default"] == [{"_id": "cf1", "name": "Recovered"}]


# ---------------------------------------------------------------------------
# RoutingManager
# ---------------------------------------------------------------------------


class TestRoutingManagerUnreadableResponses:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            [{"_id": "r1", "name": "Branch", "static-route_nexthop": "192.0.2.1"}],
            {"data": [{"_id": "r1", "name": "Branch", "static-route_nexthop": "192.0.2.1"}]},
        ],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_routes_valid_and_warm_cache(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = copy.deepcopy(payload)
        manager = RoutingManager(conn)

        result = await manager.get_routes()
        assert result == [{"_id": "r1", "name": "Branch", "static-route_nexthop": "192.0.2.1"}]
        assert cache["routes_default"] == result

        conn.request.return_value = None
        assert await manager.get_routes() == result
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_get_routes_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = RoutingManager(conn)

        assert await manager.get_routes() == []
        assert cache["routes_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_routes_rejects_unreadable_without_caching(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = RoutingManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_routes()

        assert "routes_default" not in cache
        conn._update_cache.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            [{"pfx": "192.0.2.0/24", "nh": []}],
            {"data": [{"pfx": "192.0.2.0/24", "nh": []}]},
        ],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_active_routes_valid_legacy(self, payload: Any) -> None:
        conn, _ = _make_cached_connection()
        conn.request.return_value = copy.deepcopy(payload)
        manager = RoutingManager(conn)

        result = await manager.get_active_routes()
        assert result == [{"pfx": "192.0.2.0/24", "nh": []}]
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_active_routes_rejects_unreadable_legacy_immediately(self, payload: Any) -> None:
        conn, _ = _make_cached_connection()
        conn.request.return_value = payload
        manager = RoutingManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_active_routes()

        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("v2_payload", "expected"),
        [
            (
                {"truncated": False, "items": [{"destination": "192.0.2.0/24", "nexthops": []}]},
                [{"pfx": "192.0.2.0/24", "nh": [], "metric": None}],
            ),
            (
                [{"truncated": False, "items": [{"destination": "192.0.2.0/24", "nexthops": []}]}],
                [{"pfx": "192.0.2.0/24", "nh": [], "metric": None}],
            ),
            (
                [{"destination": "192.0.2.0/24", "nexthops": []}],
                [{"pfx": "192.0.2.0/24", "nh": [], "metric": None}],
            ),
            (
                {"data": [{"destination": "192.0.2.0/24", "nexthops": []}]},
                [{"pfx": "192.0.2.0/24", "nh": [], "metric": None}],
            ),
            ({"items": []}, []),
            ([], []),
            ({"data": []}, []),
        ],
        ids=[
            "v2_items_dict",
            "v2_items_list_wrapped",
            "v2_direct_list",
            "v2_data_envelope",
            "v2_empty_items",
            "v2_empty_list",
            "v2_empty_data",
        ],
    )
    async def test_get_active_routes_valid_v2_fallback_shapes(self, v2_payload: Any, expected: list[dict]) -> None:
        conn, _ = _make_cached_connection()
        conn.request.side_effect = [{"data": []}, copy.deepcopy(v2_payload)]
        manager = RoutingManager(conn)

        assert await manager.get_active_routes() == expected
        assert [c.args[0].path for c in conn.request.call_args_list] == ["/stat/routing", "/routes"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "v2_payload",
        [
            *UNREADABLE_PAYLOADS,
            {"items": None},
            {"items": "invalid"},
            {"items": ["not_a_dict"]},
            [{"items": "invalid"}],
        ],
        ids=[
            *UNREADABLE_IDS,
            "v2_items_none",
            "v2_items_string",
            "v2_items_non_dict",
            "v2_list_wrapped_items_string",
        ],
    )
    async def test_get_active_routes_rejects_unreadable_v2_payload(self, v2_payload: Any) -> None:
        conn, _ = _make_cached_connection()
        conn.request.side_effect = [[], v2_payload]
        manager = RoutingManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_active_routes()

    @pytest.mark.asyncio
    async def test_get_active_routes_v2_error_with_empty_legacy_returns_empty(self) -> None:
        conn, _ = _make_cached_connection()
        conn.request.side_effect = [[], RuntimeError("404 from /routes")]
        manager = RoutingManager(conn)

        assert await manager.get_active_routes() == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("legacy_exc", [RuntimeError("404 Not Found"), RuntimeError("500 Server Error")])
    async def test_get_active_routes_both_endpoints_error_raises_legacy_error(self, legacy_exc: Exception) -> None:
        conn, _ = _make_cached_connection()
        conn.request.side_effect = [legacy_exc, RuntimeError("404 from /routes")]
        manager = RoutingManager(conn)

        with pytest.raises(RuntimeError, match=str(legacy_exc)):
            await manager.get_active_routes()


# ---------------------------------------------------------------------------
# AclManager
# ---------------------------------------------------------------------------


class TestAclManagerUnreadableResponses:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [
            [{"_id": "a1", "mac_acl_network_id": "net-1"}, {"_id": "a2", "mac_acl_network_id": "net-2"}],
            {"data": [{"_id": "a1", "mac_acl_network_id": "net-1"}, {"_id": "a2", "mac_acl_network_id": "net-2"}]},
        ],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_get_acl_rules_valid_filtered_and_warm_cache(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = copy.deepcopy(payload)
        manager = AclManager(conn)

        filtered = await manager.get_acl_rules(network_id="net-1")
        assert filtered == [{"_id": "a1", "mac_acl_network_id": "net-1"}]
        assert cache["acl_rules_net-1_default"] == filtered

        conn.request.return_value = None
        assert await manager.get_acl_rules(network_id="net-1") == filtered
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_get_acl_rules_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = AclManager(conn)

        assert await manager.get_acl_rules() == []
        assert cache["acl_rules_None_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_get_acl_rules_rejects_unreadable_without_caching(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = AclManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.get_acl_rules()

        assert "acl_rules_None_default" not in cache
        conn._update_cache.assert_not_called()

        # Subsequent valid response recovers cleanly
        conn.request.return_value = [{"_id": "a1", "mac_acl_network_id": "net-1"}]
        assert await manager.get_acl_rules() == [{"_id": "a1", "mac_acl_network_id": "net-1"}]
        assert cache["acl_rules_None_default"] == [{"_id": "a1", "mac_acl_network_id": "net-1"}]


# ---------------------------------------------------------------------------
# NetworkManager.list_ap_groups
# ---------------------------------------------------------------------------


class TestNetworkManagerApGroupsUnreadableResponses:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "payload",
        [[{"_id": "apg1", "name": "All APs"}], {"data": [{"_id": "apg1", "name": "All APs"}]}],
        ids=["direct_list", "wrapped_data"],
    )
    async def test_list_ap_groups_valid_and_warm_cache(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = copy.deepcopy(payload)
        manager = NetworkManager(conn)

        result = await manager.list_ap_groups()
        assert result == [{"_id": "apg1", "name": "All APs"}]
        assert cache["ap_groups_default"] == result

        conn.request.return_value = None
        assert await manager.list_ap_groups() == result
        assert conn.request.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", [[], {"data": []}], ids=["empty_list", "wrapped_empty"])
    async def test_list_ap_groups_legitimate_empty(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = NetworkManager(conn)

        assert await manager.list_ap_groups() == []
        assert cache["ap_groups_default"] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNREADABLE_PAYLOADS, ids=UNREADABLE_IDS)
    async def test_list_ap_groups_rejects_unreadable_without_caching(self, payload: Any) -> None:
        conn, cache = _make_cached_connection()
        conn.request.return_value = payload
        manager = NetworkManager(conn)

        with pytest.raises(UniFiMalformedResponseError):
            await manager.list_ap_groups()

        assert "ap_groups_default" not in cache
        conn._update_cache.assert_not_called()

        # Subsequent valid response recovers cleanly
        conn.request.return_value = [{"_id": "apg1", "name": "Recovered"}]
        assert await manager.list_ap_groups() == [{"_id": "apg1", "name": "Recovered"}]
        assert cache["ap_groups_default"] == [{"_id": "apg1", "name": "Recovered"}]
