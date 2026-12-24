"""An empty answer to a type filter says so when the filter, not the events, may be the reason."""

from __future__ import annotations

import pytest
from uiprotect.data import EventType, SmartDetectObjectType
from unifi_core.protect.event_types import detection_type_note, event_type_note, library_type


@pytest.mark.parametrize("value", ["smartDetectZone", "smart_detect", "SMART_DETECT"])
def test_library_type_reads_values_and_names(value: str) -> None:
    assert library_type(EventType, value) is EventType.SMART_DETECT


@pytest.mark.parametrize("value", ["motion", "smart_detect", "sensorOpened"])
def test_a_known_event_type_needs_no_note(value: str) -> None:
    assert event_type_note(value) is None


@pytest.mark.parametrize("value", [member.value for member in SmartDetectObjectType])
def test_a_known_detection_type_needs_no_note(value: str) -> None:
    assert detection_type_note(value) is None


def test_a_detection_type_used_as_an_event_type_points_to_detections() -> None:
    note = event_type_note("person")
    assert note is not None and "smart detection type, not an event type" in note


def test_an_event_type_used_as_a_detection_type_points_to_events() -> None:
    note = detection_type_note("motion")
    assert note is not None and "event type, not a smart detection type" in note


@pytest.mark.parametrize("describe", [event_type_note, detection_type_note])
def test_an_unknown_type_does_not_read_as_nothing_happened(describe) -> None:
    note = describe("sensorContact")
    assert note is not None and "does not show that nothing happened" in note
