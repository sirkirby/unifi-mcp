"""What the event buffer of the console a call targets holds, for the event tools and resources.

Resolved lazily, so importing this module neither imports the runtime's
managers nor registers any tool.
"""

from typing import Any, Dict

_NOT_RUNNING_HINT = (
    "The websocket listener is not running, so this buffer cannot fill. Check "
    "UNIFI_NETWORK_WEBSOCKET_ENABLED (default true) and the server startup log; use "
    "unifi_list_events for historical events."
)
_NOT_ATTACHED_HINT = (
    "The websocket listener is running but has not attached to the controller ({error}), so this "
    "buffer cannot fill; it keeps retrying. Check the server log; use unifi_list_events for "
    "historical events."
)


def get_event_manager():
    """The EventManager of the console this call targets (the one main_async starts);
    resolved lazily so importing this module does not import the runtime's managers."""
    from unifi_network_mcp.runtime import for_current_console

    return for_current_console("event_manager")


def listener_state(mgr) -> Dict[str, Any]:
    state: Dict[str, Any] = {
        "listening": bool(mgr.is_listening),
        "attached": bool(mgr.attached),
        "last_error": mgr.last_error,
        "buffer_size": mgr.buffer_size,
        "buffer_capacity": mgr.buffer_capacity,
    }
    if not state["listening"]:
        state["hint"] = _NOT_RUNNING_HINT
    elif not state["attached"]:
        state["hint"] = _NOT_ATTACHED_HINT.format(error=mgr.last_error or "unknown")
    return state
