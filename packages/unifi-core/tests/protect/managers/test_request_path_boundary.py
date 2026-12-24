"""No Protect request leaves the resource it names, whichever manager built it.

The Protect SDK joins a path to the console's address, which resolves dot
segments, so an id of ``../cameras/<id>`` would reach another resource family
than the policy gate authorized. The client here is the real SDK client with
only its last step, the send, replaced.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from unifi_core.protect.managers import connection_manager as module
from unifi_core.protect.managers.alarm_manager_service import AlarmManagerService
from unifi_core.protect.managers.connection_manager import ProtectConnectionManager
from unifi_core.protect.managers.event_manager import EventManager
from unifi_core.request_paths import InvalidRequestPathError

RETARGETING_IDS = [
    "../cameras/65f000000000000000000001",
    "%2e%2e/cameras/65f000000000000000000001",
    "%2e%2e%2fcameras%2f65f000000000000000000001",
    "%252e%252e%252fcameras",
    "..\\cameras",
    "..",
    ".",
    "a/../b",
    "a#b",
    "x?/../../cameras/65f000000000000000000001",
]


@pytest.fixture
async def connected():
    """A connection holding a real SDK client; ``sent`` lists the URLs it would send."""
    sent: list[str] = []

    async def send(_session, _method, url, *_args, **_kwargs):
        sent.append(url.raw_path)
        response = MagicMock(status=200)
        response.read = AsyncMock(return_value=b"{}")
        return response

    manager = ProtectConnectionManager("192.0.2.1", "admin", "synthetic", api_key="synthetic-key")
    with (
        patch.object(module.ProtectApiClient, "update", AsyncMock()),
        patch.object(module.ProtectApiClient, "ensure_authenticated", AsyncMock()),
        patch.object(module.ProtectApiClient, "_paced_request", staticmethod(send)),
    ):
        await manager._connect_once()
        manager._initialized = True
        yield manager, sent
        await manager._dispose_client(manager.client)


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_id", RETARGETING_IDS)
async def test_the_client_refuses_a_retargeting_path_before_sending(connected, bad_id) -> None:
    manager, sent = connected

    for call in (
        manager.client.api_request(f"automations/{bad_id}", method="patch", json={}),
        manager.client.api_request_raw(f"recognition/face/groups/{bad_id}", method="delete"),
        manager.client.api_request_raw(f"/v1/cameras/{bad_id}/snapshot", public_api=True),
    ):
        with pytest.raises(InvalidRequestPathError, match="^Invalid controller request path$"):
            await call

    assert sent == []


@pytest.mark.asyncio
async def test_ordinary_requests_are_sent_unchanged(connected) -> None:
    manager, sent = connected

    await manager.client.api_request("cameras/65f000000000000000000001")
    await manager.client.api_request_raw("protect/3f9c2a1e-1234-4abc-9def-0123456789ab", api_path="/api/v2/alarms/")
    await manager.client.api_request("events", params={"start": 1})
    await manager.client.send_alarm_webhook_public("front door; v1.2")
    await manager.client.send_alarm_webhook_public(". .")

    assert sent == [
        f"{manager.client.private_api_path}cameras/65f000000000000000000001",
        "/api/v2/alarms/protect/3f9c2a1e-1234-4abc-9def-0123456789ab",
        f"{manager.client.private_api_path}events",
        f"{manager.client.public_api_path}/v1/alarm-manager/webhook/front%20door%3B%20v1.2",
        f"{manager.client.public_api_path}/v1/alarm-manager/webhook/.%20.",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_id", [*RETARGETING_IDS, "a/b", "a?x=1", "a b"])
async def test_managers_take_an_id_as_one_segment(connected, bad_id) -> None:
    manager, sent = connected
    alarms, events = AlarmManagerService(manager), EventManager(manager)

    for call in (
        alarms.update_rule(bad_id, {"name": "x"}),
        alarms.delete_rule(bad_id),
        alarms.arm_profile(bad_id),
        alarms.disarm_profile(bad_id),
        events.get_event(bad_id),
        events.get_event(bad_id, metadata_fields=["type"]),
        events.get_event_thumbnail(bad_id),
        events.acknowledge_event(bad_id),
        events.apply_acknowledge_event(bad_id),
    ):
        with pytest.raises(InvalidRequestPathError):
            await call

    assert sent == []
