"""Strict response validation helpers for Network managers."""

from __future__ import annotations

from typing import Any

from unifi_core.exceptions import UniFiMalformedResponseError


def extract_list_response(response: Any, *, resource: str) -> list[dict[str, Any]]:
    """Extract a list of dictionaries from a controller response or raise UniFiMalformedResponseError.

    Handles both wrapped envelope formats ({"data": [...]}) and direct list payloads.
    Rejects None, empty dicts missing 'data', non-list data, and lists containing non-dict items.
    """
    if response is None:
        raise UniFiMalformedResponseError(f"Controller returned an unreadable {resource} response (null).")

    items = response.get("data") if isinstance(response, dict) else response

    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise UniFiMalformedResponseError(f"Controller returned an unreadable {resource} response.")

    return items
