"""A port-profile update is judged on the profile it leaves behind, the same in preview and confirm."""

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from unifi_core.exceptions import UniFiValidationError
from unifi_core.network.managers import switch_manager as module
from unifi_core.network.managers.switch_manager import SwitchManager
from unifi_core.network.reachability import Topology

UNPINNED = {"_id": "pp-1", "name": "Trunk", "forward": "all", "autoneg": True, "full_duplex": True}
PINNED = {**UNPINNED, "autoneg": False, "speed": 1000}


def _manager(stored: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> tuple[SwitchManager, list[Any]]:
    profile, puts = dict(stored), []

    async def request(api_request: Any) -> Any:
        if api_request.method == "put":
            puts.append(api_request.data)
            profile.update(api_request.data)
        return [dict(profile)]

    connection = MagicMock()
    connection.ensure_connected = AsyncMock(return_value=True)
    connection.request = AsyncMock(side_effect=request)
    monkeypatch.setattr(module, "read_topology", AsyncMock(return_value=Topology(devices=[], networks=[], clients=[])))
    return SwitchManager(connection), puts


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored,change",
    [
        (UNPINNED, {"autoneg": False}),
        (UNPINNED, {"speed": 1000}),
        (UNPINNED, {"full_duplex": False}),
        (PINNED, {"autoneg": True, "speed": 2500}),
    ],
)
async def test_a_half_set_pin_is_refused_by_preview_and_confirm(stored, change, monkeypatch) -> None:
    manager, puts = _manager(stored, monkeypatch)

    with pytest.raises(UniFiValidationError, match="autoneg=false"):
        await manager.assess_port_profile_change("pp-1", change)
    with pytest.raises(UniFiValidationError, match="autoneg=false"):
        await manager.update_port_profile("pp-1", change)
    assert puts == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "stored,change",
    [
        (UNPINNED, {"autoneg": False, "speed": 1000}),
        (PINNED, {"speed": 2500}),
        (PINNED, {"full_duplex": False}),
        (PINNED, {"autoneg": True}),
        # A profile the controller already stores oddly can still be sent back with another field changed.
        ({**UNPINNED, "speed": 1000, "full_duplex": False}, {"speed": 1000, "full_duplex": False, "name": "Trunk 2"}),
        ({**UNPINNED, "autoneg": False, "speed": ""}, {"autoneg": False, "name": "Trunk 2"}),
    ],
)
async def test_a_change_that_leaves_a_whole_link_setting_is_written(stored, change, monkeypatch) -> None:
    manager, puts = _manager(stored, monkeypatch)

    await manager.assess_port_profile_change("pp-1", change)
    result = await manager.update_port_profile("pp-1", change)

    assert result.success
    assert puts == [{**stored, **change}]
