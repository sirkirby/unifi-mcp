"""Live events reach listeners as whole events, from the frames the console really sends."""

from __future__ import annotations

from contextlib import suppress
from typing import Any

import pytest
from unifi_core.protect.console_client import ConsoleClient

from .fixture_console import announce_event, fixture_connection, load_fixture

STARTED = {
    "id": "evt-1",
    "modelKey": "event",
    "type": "smartDetectZone",
    "start": 1767225600000,
    "camera": "000000000000000000000002",
    "score": 80,
    "smartDetectTypes": ["person"],
    "metadata": {"weather": "rain", "detectedThumbnails": []},
}


@pytest.fixture
async def listening() -> tuple[ConsoleClient, list[dict[str, Any]]]:
    client = (await fixture_connection(load_fixture("console.json"))).client
    client.subscribe_websocket = lambda _callback: lambda: None  # no socket to open
    received: list[dict[str, Any]] = []
    client.stop_listening = client.subscribe_event_json(received.append)
    return client, received


@pytest.mark.asyncio
async def test_an_update_completes_the_event_it_belongs_to(listening) -> None:
    client, received = listening
    announce_event(client, STARTED)
    thumbnails = [{"type": "person", "croppedId": "crop-1"}]
    announce_event(
        client, {"id": "evt-1", "end": 1767225630000, "metadata": {"detectedThumbnails": thumbnails}}, "update"
    )

    started, ended = received
    assert "end" not in started and started["metadata"]["detectedThumbnails"] == []
    assert ended == STARTED | {
        "end": 1767225630000,
        "metadata": {"weather": "rain", "detectedThumbnails": thumbnails},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({}, {"weather": "rain", "nfc": {"nfcId": "card-1", "ulpId": "person-1"}}),
        ({"nfc": {"ulpId": "person-2"}}, {"weather": "rain", "nfc": {"nfcId": "card-1", "ulpId": "person-2"}}),
        ({"nfc": None}, {"weather": "rain", "nfc": None}),
    ],
    ids=["nothing", "one-nested-value", "cleared"],
)
async def test_an_update_keeps_the_metadata_it_does_not_mention(listening, change, expected) -> None:
    client, received = listening
    metadata = {"weather": "rain", "nfc": {"nfcId": "card-1", "ulpId": "person-1"}}
    announce_event(client, STARTED | {"metadata": metadata})
    announce_event(client, {"id": "evt-1", "metadata": change}, "update")
    assert [event["metadata"] for event in received] == [metadata, expected]


@pytest.mark.asyncio
async def test_a_zone_that_is_no_longer_sent_is_gone(listening) -> None:
    client, received = listening
    zones = {"1": {"level": 90, "status": "enter"}, "2": {"level": 40, "status": "enter"}}
    announce_event(client, STARTED | {"metadata": {"zonesStatus": zones}})
    announce_event(
        client, {"id": "evt-1", "metadata": {"zonesStatus": {"2": {"level": 60, "status": "moving"}}}}, "update"
    )
    assert received[-1]["metadata"] == {"zonesStatus": {"2": {"level": 60, "status": "moving"}}}


@pytest.mark.asyncio
async def test_a_removed_event_is_forgotten(listening) -> None:
    client, received = listening
    announce_event(client, STARTED)
    with suppress(AttributeError):  # uiprotect 16 itself stumbles over a removed event, after Core has seen it
        announce_event(client, {"id": "evt-1"}, "remove")
    announce_event(client, {"id": "evt-1", "end": 1767225630000}, "update")
    assert received == [STARTED]


@pytest.mark.asyncio
async def test_a_change_to_a_device_is_not_an_event(listening) -> None:
    client, received = listening
    announce_event(client, {"id": STARTED["camera"], "type": "UVC G4 Pro"}, "update", model="camera")
    assert received == []


@pytest.mark.asyncio
async def test_a_type_uiprotect_does_not_know_is_delivered(listening) -> None:
    client, received = listening
    announce_event(client, STARTED | {"type": "automationDeleted"})
    assert [event["type"] for event in received] == ["automationDeleted"]


@pytest.mark.asyncio
async def test_a_change_to_an_event_from_before_is_left_out_until_its_type_is_known(listening) -> None:
    client, received = listening
    announce_event(client, {"id": "evt-1", "end": 1767225630000}, "update")
    assert received == []
    announce_event(client, STARTED, "update")
    assert [event["id"] for event in received] == ["evt-1"]


@pytest.mark.asyncio
async def test_a_failing_listener_does_not_stop_uiprotect(listening, monkeypatch) -> None:
    client, _ = listening
    monkeypatch.setattr(client, "_on_event", lambda _event: 1 / 0)
    announce_event(client, STARTED)
    assert "evt-1" in client.bootstrap.events


@pytest.mark.asyncio
async def test_nothing_arrives_after_unsubscribing(listening) -> None:
    client, received = listening
    client.stop_listening()
    announce_event(client, STARTED)
    assert received == []
