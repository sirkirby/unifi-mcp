"""Unit tests for read-only Network 11+ Matter and Thread MCP tools."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from unifi_core.exceptions import UniFiAuthError, UniFiOperationError
from unifi_core.network.managers.matter_manager import MatterManager, matter_session_required_message

SAMPLE_THREAD_NETWORK = {
    "name": "HomeThread",
    "extended_pan_id": "dead00beef00cafe",
    "channel": 15,
    "devices": 4,
    "controller": "HOME_ASSISTANT",
    "last_seen_at": 1735689600,
    "border_routers": [
        {
            "name": "Living Room Apple TV",
            "model_name": "Apple TV 4K",
            "vendor_name": "Apple",
            "mac": "aa:bb:cc:dd:ee:01",
            "ip": "192.0.2.20",
            "thread_version": "1.3",
            "network_name": "HomeThread",
            "extended_address": "1122334455667788",
            "reporter_mac": "aa:bb:cc:dd:ee:ff",
            "fresh": True,
            "first_seen_at": 1735603200,
            "last_seen_at": 1735689600,
            "fingerprint": {"internal_hash": "must-not-leak"},
            "commission_token": "secret-router-token",
        }
    ],
    "fabrics": [
        {
            "label": "Home Assistant",
            "vendor_id": 4939,
            "vendor_name": "Nabu Casa",
        }
    ],
}

SAMPLE_MATTER_NODE = {
    "node_id": 42,
    "display_name": "Office Smart Plug",
    "device_name": "Eve Energy",
    "status": "COMMISSIONED",
    "controller": "HOME_ASSISTANT",
    "channel": 15,
    "client_id": "thread-client-42",
    "has_identify": True,
    "error_code": None,
    "created_at": 1735603200000,
    "finished_at": 1735603260000,
    "setup_code": "MT:Y.K9042C00KA0648G00",
    "commission_token": "secret-commission-token",
    "pairing_code": "34970112332",
}


@pytest.fixture
def mock_matter_manager(monkeypatch):
    from unifi_network_mcp.tools import matter

    mgr = MagicMock()
    mgr.list_thread_networks = AsyncMock(return_value=[SAMPLE_THREAD_NETWORK])
    mgr.list_matter_nodes = AsyncMock(return_value=[SAMPLE_MATTER_NODE])
    monkeypatch.setattr(matter, "matter_manager", mgr)
    return mgr


@pytest.mark.asyncio
async def test_list_thread_networks_success(mock_matter_manager):
    from unifi_network_mcp.tools.matter import list_thread_networks

    result = await list_thread_networks()
    assert result == {
        "success": True,
        "data": [
            {
                "name": "HomeThread",
                "extended_pan_id": "dead00beef00cafe",
                "channel": 15,
                "device_count": 4,
                "controller": "HOME_ASSISTANT",
                "border_routers": [
                    {
                        "name": "Living Room Apple TV",
                        "model": "Apple TV 4K",
                        "vendor": "Apple",
                        "mac": "aa:bb:cc:dd:ee:01",
                        "ip": "192.0.2.20",
                        "thread_version": "1.3",
                        "network_name": "HomeThread",
                        "extended_address": "1122334455667788",
                        "reporter_mac": "aa:bb:cc:dd:ee:ff",
                        "fresh": True,
                        "first_seen": "2024-12-31T00:00:00+00:00",
                        "last_seen": "2025-01-01T00:00:00+00:00",
                    }
                ],
                "fabrics": [
                    {
                        "label": "Home Assistant",
                        "vendor_id": 4939,
                        "vendor_name": "Nabu Casa",
                    }
                ],
                "last_seen": "2025-01-01T00:00:00+00:00",
            }
        ],
    }
    serialized = str(result)
    assert "must-not-leak" not in serialized
    assert "secret-router-token" not in serialized


@pytest.mark.asyncio
async def test_list_matter_nodes_success_and_scrubs_secrets(mock_matter_manager):
    from unifi_network_mcp.tools.matter import list_matter_nodes

    result = await list_matter_nodes()
    assert result == {
        "success": True,
        "data": [
            {
                "node_id": 42,
                "name": "Office Smart Plug",
                "device_name": "Eve Energy",
                "status": "COMMISSIONED",
                "controller": "HOME_ASSISTANT",
                "channel": 15,
                "thread_client_id": "thread-client-42",
                "has_identify": True,
                "error_code": None,
                "created_at": "2024-12-31T00:00:00+00:00",
                "finished_at": "2024-12-31T00:01:00+00:00",
            }
        ],
    }
    serialized = str(result)
    assert "MT:Y.K9042C00KA0648G00" not in serialized
    assert "secret-commission-token" not in serialized
    assert "34970112332" not in serialized
    assert "setup_code" not in serialized


@pytest.mark.asyncio
async def test_list_thread_networks_empty(mock_matter_manager):
    from unifi_network_mcp.tools.matter import list_thread_networks

    mock_matter_manager.list_thread_networks.return_value = []
    assert await list_thread_networks() == {"success": True, "data": []}


@pytest.mark.asyncio
async def test_list_matter_nodes_empty(mock_matter_manager):
    from unifi_network_mcp.tools.matter import list_matter_nodes

    mock_matter_manager.list_matter_nodes.return_value = []
    assert await list_matter_nodes() == {"success": True, "data": []}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_attr,mgr_method",
    [
        ("list_thread_networks", "list_thread_networks"),
        ("list_matter_nodes", "list_matter_nodes"),
    ],
)
async def test_session_auth_required_error(mock_matter_manager, caplog, tool_attr, mgr_method):
    from unifi_network_mcp.tools import matter

    expected_msg = matter_session_required_message("NETWORK")
    getattr(mock_matter_manager, mgr_method).side_effect = UniFiAuthError(expected_msg)
    result = await getattr(matter, tool_attr)()
    assert result == {"success": False, "error": expected_msg}
    assert "UniFiAuthError" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_attr,mgr_method",
    [
        ("list_thread_networks", "list_thread_networks"),
        ("list_matter_nodes", "list_matter_nodes"),
    ],
)
async def test_operation_error_propagates_safe_message(mock_matter_manager, caplog, tool_attr, mgr_method):
    from unifi_network_mcp.tools import matter

    safe_msg = "Failed to list Matter nodes: the controller returned an unexpected response shape."
    getattr(mock_matter_manager, mgr_method).side_effect = UniFiOperationError(safe_msg)
    result = await getattr(matter, tool_attr)()
    assert result == {"success": False, "error": safe_msg}
    assert "UniFiOperationError" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_attr,mgr_method,expected_error",
    [
        ("list_thread_networks", "list_thread_networks", "Failed to list Thread networks (RuntimeError)."),
        ("list_matter_nodes", "list_matter_nodes", "Failed to list Matter nodes (RuntimeError)."),
    ],
)
async def test_unexpected_exception_hides_raw_message(
    mock_matter_manager, caplog, tool_attr, mgr_method, expected_error
):
    from unifi_network_mcp.tools import matter

    getattr(mock_matter_manager, mgr_method).side_effect = RuntimeError("sensitive-controller-body")
    result = await getattr(matter, tool_attr)()
    assert result == {"success": False, "error": expected_error}
    assert "sensitive-controller-body" not in str(result)
    assert "sensitive-controller-body" not in caplog.text


@pytest.mark.asyncio
async def test_redaction_policy_is_invoked(mock_matter_manager, monkeypatch):
    from unifi_network_mcp.tools import matter

    calls: list[bool] = []

    def _spy_redact(value, *, redact_sensitive: bool = True):
        calls.append(redact_sensitive)
        return value

    monkeypatch.setattr(matter, "redact_sensitive_fields", _spy_redact)
    monkeypatch.setattr(matter, "should_redact_sensitive_fields", lambda: True)
    await matter.list_thread_networks()
    monkeypatch.setattr(matter, "should_redact_sensitive_fields", lambda: False)
    await matter.list_matter_nodes()
    assert calls == [True, False]


def test_tool_annotations_and_descriptions():
    from unifi_network_mcp.runtime import server
    from unifi_network_mcp.tools import matter  # noqa: F401 - decorator registration

    for name in ("unifi_list_thread_networks", "unifi_list_matter_nodes"):
        tool = server._tool_manager._tools[name]
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.idempotent_hint is True
        assert tool.annotations.open_world_hint is False
        assert "thread_client_id" in tool.description
        assert "unifi_list_clients(filter_type='thread')" in tool.description


def test_get_matter_manager_is_cached_singleton(monkeypatch):
    from unifi_network_mcp import runtime

    fake_cm = MagicMock()
    monkeypatch.setattr(runtime, "get_connection_manager", lambda: fake_cm)
    runtime.get_matter_manager.cache_clear()
    try:
        first = runtime.get_matter_manager()
        second = runtime.get_matter_manager()
        assert isinstance(first, MatterManager)
        assert first is second
        assert first._connection is fake_cm
    finally:
        runtime.get_matter_manager.cache_clear()
