"""Which event and detection types uiprotect knows, and what to say about one it does not."""

from __future__ import annotations

from typing import TypeVar

from uiprotect.data import EventType, SmartDetectObjectType

_LibraryType = TypeVar("_LibraryType", EventType, SmartDetectObjectType)


def library_type(enum: type[_LibraryType], value: str) -> _LibraryType | None:
    """The uiprotect member *value* names, by its value or its name; None for a type uiprotect does not know."""
    try:
        return enum(value)
    except ValueError:
        return next((member for member in enum if member.name.lower() == value.lower()), None)


def event_type_note(value: str) -> str | None:
    """Why an event query for *value* may have matched nothing; None when *value* is a known event type.

    The NVR records types uiprotect has no name for, and answers a type that
    does not exist with an empty list. Only the caller, seeing no rows, can say
    that the empty answer may be about the filter and not about the events.
    """
    if library_type(EventType, value) is not None:
        return None
    if library_type(SmartDetectObjectType, value) is not None:
        return (
            f"No events matched because '{value}' is a smart detection type, not an event type. "
            f"List smart detections with detection type '{value}' instead."
        )
    return _unknown(value, "event type")


def detection_type_note(value: str) -> str | None:
    """Why a detection query for *value* may have matched nothing; None when *value* is a known detection type."""
    if library_type(SmartDetectObjectType, value) is not None:
        return None
    if library_type(EventType, value) is not None:
        return (
            f"No detections matched because '{value}' is an event type, not a smart detection type. "
            f"List events with event type '{value}' instead."
        )
    return _unknown(value, "smart detection type")


def _unknown(value: str, kind: str) -> str:
    return (
        f"'{value}' is not a known {kind}, so this empty answer does not show that nothing happened. "
        f"Check the spelling, or leave the filter out."
    )
