"""A rejected caller value is named by its field and expected shape, never repeated.

A caller can paste the wrong thing into a field: a password into an address, a
token into a mode. Each validator here gets a credential-like value and must
reject it without the value reaching the exception's message, anything it is
chained to, or the log. The exception class is unchanged.
"""

from __future__ import annotations

import logging
import traceback
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from unifi_core.access.managers.event_manager import _parse_iso_timestamp
from unifi_core.exceptions import UniFiValidationError
from unifi_core.network.managers.device_manager import DeviceManager
from unifi_core.network.managers.stats_manager import _resolve_granularity
from unifi_core.network.models.devices import antenna_change, ip_settings_change, validate_radio_update
from unifi_core.network.models.networks import validate_create, validate_update
from unifi_core.network.models.route import validate_static_route_fields
from unifi_core.network.time_window import duration_hours, parse_window_bound
from unifi_core.protect.managers.ai_manager import AiManager, AiPolicyNotToggleable
from unifi_core.protect.managers.camera_manager import CameraManager
from unifi_core.protect.managers.event_manager import EventManager as ProtectEventManager
from unifi_core.protect.models.cameras import normalize_hdr_mode

from tests.access.managers.test_event_manager_histogram import _manager as access_event_manager

SECRET = "Hunter2-credential-7f3a9c"

_DEVICE = {"type": "uap", "config_network": {"type": "dhcp"}}
_STATIC = {"ip": "192.0.2.10", "netmask": "255.255.255.0", "gateway": "192.0.2.1"}
_ANTENNAS = {"antenna_table": [{"id": 4, "name": "Internal", "default": True}], "radio_table": []}
_ROUTE = {"name": "x", "network": "10.0.0.0/24", "nexthop": "192.0.2.1"}


def _protect_detection_search(**overrides):
    params = {"labels": ["object:person"], "limit": 10, "order": "desc", "exclude_motion": True, **overrides}
    return ProtectEventManager(MagicMock())._build_detection_search_params(**params)


SYNC_CASES = {
    "device ip": (ValueError, lambda: ip_settings_change(_DEVICE, "static", **{**_STATIC, "ip": SECRET})),
    "device gateway": (ValueError, lambda: ip_settings_change(_DEVICE, "static", **{**_STATIC, "gateway": SECRET})),
    "device netmask": (ValueError, lambda: ip_settings_change(_DEVICE, "static", **{**_STATIC, "netmask": SECRET})),
    "device dns1": (ValueError, lambda: ip_settings_change(_DEVICE, "static", **_STATIC, dns1=SECRET)),
    "device ip mode": (ValueError, lambda: ip_settings_change(_DEVICE, SECRET)),
    "radio": (ValueError, lambda: validate_radio_update(SECRET, {})),
    "radio tx_power_mode": (ValueError, lambda: validate_radio_update("na", {"tx_power_mode": SECRET})),
    "radio ht": (ValueError, lambda: validate_radio_update("na", {"ht": SECRET})),
    "antenna_id": (ValueError, lambda: antenna_change(_ANTENNAS, SECRET)),
    "network enum": (ValueError, lambda: validate_update({"wan_type": SECRET})),
    "network purpose": (ValueError, lambda: validate_create({"name": "n", "purpose": SECRET})),
    "route network": (
        ValueError,
        lambda: validate_static_route_fields({**_ROUTE, "network": SECRET}, require_complete=True),
    ),
    "route nexthop": (
        ValueError,
        lambda: validate_static_route_fields({**_ROUTE, "nexthop": SECRET}, require_complete=True),
    ),
    "stats granularity": (ValueError, lambda: _resolve_granularity(SECRET)),
    "window duration": (ValueError, lambda: duration_hours(SECRET)),
    "window bound": (ValueError, lambda: parse_window_bound(SECRET)),
    "access timestamp": (ValueError, lambda: _parse_iso_timestamp(SECRET, "start")),
    "protect hdr_mode": (ValueError, lambda: normalize_hdr_mode(SECRET)),
    "protect rtsp quality": (
        ValueError,
        lambda: CameraManager._get_rtsp_channel(SimpleNamespace(channels=[SimpleNamespace(name="High")]), SECRET),
    ),
    "protect detection label": (ValueError, lambda: _protect_detection_search(labels=[SECRET])),
    "protect detection order": (ValueError, lambda: _protect_detection_search(order=SECRET)),
}

ASYNC_CASES = {
    "network outdoor mode": (
        UniFiValidationError,
        lambda: DeviceManager(MagicMock()).set_device_outdoor_mode("aa:bb:cc:dd:ee:ff", SECRET),
    ),
    "protect ai policy": (AiPolicyNotToggleable, lambda: AiManager(MagicMock())._current_policy(SECRET)),
    "access topic": (ValueError, lambda: access_event_manager().list_events(topic=SECRET)),
}


def _assert_value_free(error: BaseException, caplog: pytest.LogCaptureFixture) -> None:
    rendered = "".join(traceback.format_exception(error)) + repr(error.args)
    chained = error.__cause__ or error.__context__
    while chained is not None:
        rendered += str(chained)
        chained = chained.__cause__ or chained.__context__
    assert SECRET not in rendered
    assert SECRET.lower() not in rendered.lower()
    assert SECRET not in caplog.text


@pytest.mark.parametrize("case", sorted(SYNC_CASES))
def test_a_rejected_value_is_not_repeated(case, caplog):
    raised, call = SYNC_CASES[case]
    caplog.set_level(logging.DEBUG)
    with pytest.raises(raised) as excinfo:
        call()
    assert type(excinfo.value) is raised
    _assert_value_free(excinfo.value, caplog)


@pytest.mark.parametrize("case", sorted(ASYNC_CASES))
async def test_a_rejected_value_is_not_repeated_by_a_manager(case, caplog):
    raised, call = ASYNC_CASES[case]
    caplog.set_level(logging.DEBUG)
    with pytest.raises(raised) as excinfo:
        await call()
    assert type(excinfo.value) is raised
    _assert_value_free(excinfo.value, caplog)
