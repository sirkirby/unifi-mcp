"""Tests for port profile tool functions.

Tests tool-layer behavior: which keys reach the controller payload, and the
preview/confirm flow. Manager-level tests live in test_switch_manager.py.
"""

import os
from unittest.mock import AsyncMock, patch

import pytest

from unifi_core.write_verification import WriteVerificationResult

os.environ.setdefault("UNIFI_HOST", "127.0.0.1")
os.environ.setdefault("UNIFI_USERNAME", "test")
os.environ.setdefault("UNIFI_PASSWORD", "test")


async def _create_preview(**kwargs):
    """Run create_port_profile in preview mode and return the create payload."""
    from unifi_network_mcp.tools.switch import create_port_profile

    result = await create_port_profile(confirm=False, **kwargs)
    assert result["success"] is True, result
    return result["preview"]["will_create"]


class TestCreatePortProfileDefaults:
    """Defaults the caller accepts must actually be sent.

    These fields were only added to the payload when they *differed* from the
    tool's own documented default, so taking the default sent no key at all and
    the controller applied its own. For poe_mode that means a profile created
    with the documented default 'auto' came back with Auto PoE unchecked —
    de-energising anything wired through a port using it.
    """

    @pytest.mark.asyncio
    async def test_defaults_are_sent(self) -> None:
        payload = await _create_preview(name="P", forward="native")
        assert payload["poe_mode"] == "auto"
        assert payload["stp_port_mode"] is True
        assert payload["isolation"] is False

    @pytest.mark.asyncio
    async def test_non_default_values_still_sent(self) -> None:
        payload = await _create_preview(name="P", forward="all", poe_mode="off", stp_port_mode=False, isolation=True)
        assert payload["poe_mode"] == "off"
        assert payload["stp_port_mode"] is False
        assert payload["isolation"] is True


class TestCreatePortProfileAccessPort:
    """An access port must be expressible in a single create call."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "kwargs",
        [
            {"name": "Access", "forward": "native", "tagged_vlan_mgmt": "block_all"},
            {
                "name": "Trunk",
                "forward": "customize",
                "tagged_vlan_mgmt": "custom",
                "tagged_networkconf_ids": ["net-1", "net-2"],
            },
            {
                "name": "Trunk",
                "forward": "customize",
                "tagged_vlan_mgmt": "custom",
                "excluded_networkconf_ids": ["net-9"],
            },
            {
                "name": "Access",
                "forward": "native",
                "tagged_vlan_mgmt": "block_all",
                "stp_edge_state": "enabled",
                "stp_bpdu_guard_enabled": True,
                "stp_uplink": False,
            },
            {"name": "Trunk 1G", "forward": "all", "autoneg": False, "speed": 1000, "full_duplex": True},
            {"name": "Trunk", "forward": "all", "flow_control_enabled": True, "lldpmed_enabled": False},
        ],
        ids=[
            "tagged_vlan_mgmt",
            "tagged_networkconf_ids",
            "excluded_networkconf_ids",
            "port_mode_edge_fields",
            "link_fields",
            "flow_control_and_lldp_med",
        ],
    )
    async def test_fields_reachable_from_create(self, kwargs: dict) -> None:
        payload = await _create_preview(**kwargs)
        for key, value in kwargs.items():
            assert payload[key] == value

    @pytest.mark.asyncio
    async def test_omitted_optional_fields_are_not_sent(self) -> None:
        """Fields the caller never mentions stay absent so the controller keeps its own."""
        payload = await _create_preview(name="P", forward="native")
        for key in (
            "tagged_vlan_mgmt",
            "excluded_networkconf_ids",
            "tagged_networkconf_ids",
            "stp_edge_state",
            "stp_bpdu_guard_enabled",
            "stp_uplink",
            "stormctrl_bcast_enabled",
            "stormctrl_bcast_rate",
            "stormctrl_mcast_enabled",
            "stormctrl_mcast_rate",
            "stormctrl_ucast_enabled",
            "stormctrl_ucast_rate",
            "autoneg",
            "speed",
            "full_duplex",
            "flow_control_enabled",
            "lldpmed_enabled",
        ):
            assert key not in payload, f"{key!r} should not be sent when not requested"


class TestPortProfileWriteVerification:
    """A write the controller rewrote must not be reported as a plain success.

    The controller silently normalizes some values — asking for an access port
    (`forward: 'native'`) without `tagged_vlan_mgmt` produced a trunk
    (`forward: 'all'`) and still returned "created/updated successfully". The
    tools now compare what was requested against what the controller stored.
    """

    @pytest.mark.asyncio
    async def test_update_surfaces_structured_verification_failure(self) -> None:
        """A coerced write exposes that the mutation landed and names the field."""
        from unifi_network_mcp.tools.switch import update_port_profile

        with patch("unifi_network_mcp.tools.switch.switch_manager") as mock_mgr:
            mock_mgr._connection.site = "default"
            mock_mgr.update_port_profile = AsyncMock(
                return_value=WriteVerificationResult(
                    success=False,
                    mutation_applied=True,
                    operation="update",
                    resource={"_id": "pp1", "forward": "all"},
                    error="Controller accepted and applied the update request but persisted different values.",
                    coerced_fields=("forward",),
                    metadata={"profile_id": "pp1"},
                )
            )

            result = await update_port_profile(
                profile_id="pp1",
                profile_data={"forward": "native"},
                confirm=True,
            )

        assert result["success"] is False, result
        assert result["mutation_applied"] is True
        assert result["coerced_fields"] == ["forward"]
        assert result["details_after_attempt"]["forward"] == "all"

    @pytest.mark.asyncio
    async def test_create_reports_coerced_field(self) -> None:
        from unifi_network_mcp.tools.switch import create_port_profile

        with patch("unifi_network_mcp.tools.switch.switch_manager") as mock_mgr:
            mock_mgr._connection.site = "default"
            mock_mgr.create_port_profile = AsyncMock(
                return_value=WriteVerificationResult(
                    success=False,
                    mutation_applied=True,
                    operation="create",
                    resource={"_id": "pp2", "name": "Access", "forward": "all"},
                    error="Controller accepted and applied the create request but persisted different values.",
                    coerced_fields=("forward",),
                    metadata={"profile_id": "pp2"},
                )
            )

            result = await create_port_profile(
                name="Access",
                forward="native",
                stp_port_mode=True,
                confirm=True,
            )

        assert result["success"] is False, result
        assert result["mutation_applied"] is True
        assert result["coerced_fields"] == ["forward"]
        assert result["details_after_attempt"]["forward"] == "all"

    @pytest.mark.asyncio
    async def test_create_does_not_flag_keys_the_controller_omits(self) -> None:
        """An access profile carries no tagged_networkconf_ids key at all.

        Treating an absent key as a rewritten value reported a correct create as
        a failure — and create is not idempotent, so a caller retrying on that
        false negative would make a duplicate profile.
        """
        created = {
            "_id": "pp4",
            "name": "Access",
            "forward": "native",
            "tagged_vlan_mgmt": "block_all",
            "poe_mode": "auto",
            "isolation": False,
            "stp_port_mode": True,
        }
        from unifi_network_mcp.tools.switch import create_port_profile

        with patch("unifi_network_mcp.tools.switch.switch_manager") as mock_mgr:
            mock_mgr._connection.site = "default"
            mock_mgr.create_port_profile = AsyncMock(
                return_value=WriteVerificationResult(
                    success=True,
                    mutation_applied=True,
                    operation="create",
                    resource=created,
                    persisted_fields=("forward", "name", "tagged_vlan_mgmt"),
                    metadata={"profile_id": "pp4"},
                )
            )
            result = await create_port_profile(
                name="Access",
                forward="native",
                tagged_vlan_mgmt="block_all",
                tagged_networkconf_ids=[],
                confirm=True,
            )

        assert result["success"] is True, result
        assert result["coerced_fields"] == []
        assert result["details"]["_id"] == "pp4"


@pytest.fixture
def _no_reachability_read():
    """The preview reads the site to judge reachability; Core's reachability tests cover that."""
    with patch("unifi_network_mcp.tools.switch.switch_manager.assess_port_profile_change", AsyncMock(return_value={})):
        yield


@pytest.mark.usefixtures("_no_reachability_read")
class TestUpdatePortProfilePreview:
    @pytest.mark.asyncio
    async def test_preview_warns_about_ignored_fields(self) -> None:
        """The preview is where the caller decides whether to commit, so the
        fields that will be dropped must be visible there too."""
        from unifi_network_mcp.tools.switch import update_port_profile

        result = await update_port_profile(
            profile_id="pp1",
            profile_data={"forward": "native", "attr_no_delete": True},
            confirm=False,
        )

        warnings = result.get("warnings") or []
        assert any("attr_no_delete" in w for w in warnings), result

    @pytest.mark.asyncio
    async def test_fully_unsupported_payload_names_the_fields(self) -> None:
        from unifi_network_mcp.tools.switch import update_port_profile

        result = await update_port_profile(
            profile_id="pp1",
            profile_data={"attr_no_delete": True},
            confirm=True,
        )

        assert result["success"] is False
        assert "attr_no_delete" in result["error"]
        assert "not supported" in result["error"]


@pytest.mark.usefixtures("_no_reachability_read")
class TestStormControlWritePath:
    """Storm control (broadcast/multicast/unknown-unicast) is a writable field."""

    @pytest.mark.asyncio
    async def test_create_accepts_storm_control(self) -> None:
        payload = await _create_preview(
            name="Storm",
            forward="native",
            stormctrl_bcast_enabled=True,
            stormctrl_bcast_rate=1000,
            stormctrl_mcast_enabled=True,
            stormctrl_mcast_rate=500,
            stormctrl_ucast_enabled=False,
            stormctrl_ucast_rate=2000,
        )
        assert payload["stormctrl_bcast_enabled"] is True
        assert payload["stormctrl_bcast_rate"] == 1000
        assert payload["stormctrl_mcast_enabled"] is True
        assert payload["stormctrl_mcast_rate"] == 500
        assert payload["stormctrl_ucast_enabled"] is False
        assert payload["stormctrl_ucast_rate"] == 2000

    @pytest.mark.asyncio
    async def test_update_accepts_storm_control_without_warning(self) -> None:
        from unifi_network_mcp.tools.switch import update_port_profile

        result = await update_port_profile(
            profile_id="pp1",
            profile_data={"stormctrl_bcast_enabled": True, "stormctrl_bcast_rate": 1000},
            confirm=False,
        )
        assert result["success"] is True, result
        warnings = result.get("warnings") or []
        assert not any("stormctrl" in w for w in warnings), result

    @pytest.mark.asyncio
    async def test_confirmed_update_forwards_all_storm_control_fields(self) -> None:
        from unifi_network_mcp.tools.switch import update_port_profile

        fields = {
            "stormctrl_bcast_enabled": True,
            "stormctrl_bcast_rate": 500,
            "stormctrl_mcast_enabled": False,
            "stormctrl_mcast_rate": 1000,
            "stormctrl_ucast_enabled": True,
            "stormctrl_ucast_rate": 1500,
        }
        with patch("unifi_network_mcp.tools.switch.switch_manager") as mock_mgr:
            mock_mgr._connection.site = "default"
            mock_mgr.update_port_profile = AsyncMock(
                return_value=WriteVerificationResult(
                    success=True,
                    mutation_applied=True,
                    operation="update",
                    resource={"_id": "pp1", **fields},
                    persisted_fields=tuple(fields),
                    metadata={"profile_id": "pp1"},
                )
            )

            result = await update_port_profile("pp1", fields, confirm=True)

        assert result["success"] is True
        mock_mgr.update_port_profile.assert_awaited_once_with("pp1", fields)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("value", (-1, 14_880_001, True, 1.5, "100"))
    async def test_update_rejects_invalid_storm_control_rate(self, value: object) -> None:
        from unifi_network_mcp.tools.switch import update_port_profile

        result = await update_port_profile(
            profile_id="pp1",
            profile_data={"stormctrl_bcast_rate": value},
            confirm=False,
        )
        assert result["success"] is False
        assert "Invalid port profile update data" in result["error"]
