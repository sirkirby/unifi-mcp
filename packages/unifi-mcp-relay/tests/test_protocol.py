import json
from pathlib import Path

import pytest
from unifi_mcp_relay.protocol import (
    CONSOLE_TARGETING_CAPABILITY,
    PROTOCOL_VERSION,
    RESOURCES_CAPABILITY,
    CatalogUpdateMessage,
    HeartbeatAckMessage,
    RegisteredMessage,
    RegisterMessage,
    ResourceInfo,
    ResourceReadMessage,
    ResourceResultMessage,
    ServerConsoles,
    ToolCallMessage,
    ToolInfo,
    ToolResultMessage,
    parse_message,
)

FIXTURES_DIR = Path(__file__).resolve().parents[3] / "tests" / "fixtures"


def test_register_message_serialization():
    tool = ToolInfo(
        name="list_devices",
        title="List Devices",
        description="List devices",
        input_schema={"type": "object"},
        annotations={
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
        server_origin="unifi-network-mcp",
    )
    msg = RegisterMessage(token="test-token", location_name="Home Lab", tools=[tool], capabilities=["fan_out_v1"])
    data = json.loads(msg.to_json())
    assert data["type"] == "register"
    assert data["protocol_version"] == PROTOCOL_VERSION
    assert data["location_name"] == "Home Lab"
    assert len(data["tools"]) == 1
    assert data["tools"][0]["name"] == "list_devices"
    assert data["tools"][0]["title"] == "List Devices"
    assert data["tools"][0]["annotations"] == tool.annotations


def test_catalog_update_serialization_preserves_annotations():
    tool = ToolInfo(
        name="list_devices",
        description="List devices",
        annotations={"readOnlyHint": True, "openWorldHint": False},
    )

    data = json.loads(CatalogUpdateMessage(tools=[tool]).to_json())

    assert data["tools"][0]["annotations"] == tool.annotations


def test_register_message_matches_worker_contract_fixture():
    tool = ToolInfo(
        name="list_devices",
        title="List Devices",
        description="List devices",
        input_schema={"type": "object", "properties": {"site": {"type": "string"}}},
        annotations={"readOnlyHint": True, "openWorldHint": False},
        server_origin="unifi-network-mcp",
        permission_action="read",
    )
    msg = RegisterMessage(
        token="test-token",
        location_name="Home Lab",
        tools=[tool],
        servers=[ServerConsoles(server="unifi-network-mcp")],
    )

    fixture = json.loads((FIXTURES_DIR / "relay_register_with_metadata.json").read_text())

    assert json.loads(msg.to_json()) == fixture


def test_register_message_with_consoles_matches_worker_contract_fixture():
    """The worker test reads the same file, so the two sides of the wire cannot drift."""
    fixture = json.loads((FIXTURES_DIR / "relay_register_with_consoles.json").read_text())
    tools = [
        ToolInfo(
            name=entry["name"],
            title=entry["title"],
            description=entry["description"],
            input_schema=entry["input_schema"],
            annotations=entry["annotations"],
            server_origin=entry["server_origin"],
            permission_action=entry["permission_action"],
            risk=entry["risk"],
        )
        for entry in fixture["tools"]
    ]
    servers = [
        ServerConsoles(server=entry["server"], consoles=tuple(entry["consoles"])) for entry in fixture["servers"]
    ]
    msg = RegisterMessage(token="test-token", location_name="lake-house", tools=tools, servers=servers)

    assert json.loads(msg.to_json()) == fixture
    assert CONSOLE_TARGETING_CAPABILITY in fixture["capabilities"]


def test_server_error_is_registered_for_the_worker_to_report():
    wire = ServerConsoles(server="unifi-network-mcp", error="no consoles").to_wire()
    assert wire == {"server": "unifi-network-mcp", "consoles": None, "error": "no consoles"}


def test_tool_call_names_its_server_when_the_worker_routes_by_console():
    raw = json.dumps(
        {"type": "tool_call", "call_id": "c1", "tool_name": "t", "arguments": {}, "server": "unifi-network-mcp#2"}
    )
    assert parse_message(raw).server == "unifi-network-mcp#2"
    assert parse_message(json.dumps({"type": "tool_call", "call_id": "c1", "tool_name": "t"})).server is None


def test_parse_registered_message():
    raw = json.dumps({"type": "registered", "location_id": "loc_abc123", "location_name": "Home Lab"})
    msg = parse_message(raw)
    assert isinstance(msg, RegisteredMessage)
    assert msg.location_id == "loc_abc123"


def test_parse_tool_call_message():
    raw = json.dumps(
        {
            "type": "tool_call",
            "call_id": "uuid-123",
            "tool_name": "list_devices",
            "arguments": {"compact": True},
            "timeout_ms": 30000,
        }
    )
    msg = parse_message(raw)
    assert isinstance(msg, ToolCallMessage)
    assert msg.call_id == "uuid-123"
    assert msg.tool_name == "list_devices"
    assert msg.arguments == {"compact": True}


def test_tool_result_success_serialization():
    msg = ToolResultMessage(call_id="uuid-123", result={"success": True, "data": [1, 2, 3]})
    data = json.loads(msg.to_json())
    assert data["type"] == "tool_result"
    assert data["call_id"] == "uuid-123"
    assert data["result"]["success"] is True
    assert "error" not in data


def test_tool_result_transport_error_serialization():
    msg = ToolResultMessage(call_id="uuid-123", error="Connection refused")
    data = json.loads(msg.to_json())
    assert data["type"] == "tool_result"
    assert data["error"] == "Connection refused"
    assert "result" not in data


def test_heartbeat_ack_serialization():
    msg = HeartbeatAckMessage()
    data = json.loads(msg.to_json())
    assert data["type"] == "heartbeat_ack"


@pytest.mark.parametrize(
    "raw",
    [
        json.dumps({"type": "unknown_thing", "data": 123}),
        "this is not json {{{",
        json.dumps({"type": "registered", "location_name": "Test"}),
        json.dumps({"type": "tool_call", "tool_name": "some_tool", "arguments": {}}),
        json.dumps({"type": "tool_call", "call_id": "123", "arguments": {}}),
        json.dumps({"type": "catalog_update", "tools": []}),
    ],
)
def test_parse_invalid_or_unknown_message_returns_none(raw):
    assert parse_message(raw) is None


def test_register_message_with_resources_matches_worker_contract_fixture():
    """Resources travel on each server's entry; the worker test reads the same file."""
    fixture = json.loads((FIXTURES_DIR / "relay_register_with_resources.json").read_text())
    tools = [
        ToolInfo(
            name=entry["name"],
            title=entry["title"],
            description=entry["description"],
            input_schema=entry["input_schema"],
            annotations=entry["annotations"],
            server_origin=entry["server_origin"],
            permission_action=entry["permission_action"],
            risk=entry["risk"],
        )
        for entry in fixture["tools"]
    ]
    servers = [
        ServerConsoles(
            server=entry["server"],
            consoles=tuple(entry["consoles"]),
            resources=tuple(
                ResourceInfo(
                    uri=resource["uri"],
                    name=resource["name"],
                    template=resource["template"],
                    title=resource.get("title"),
                    description=resource.get("description"),
                    mime_type=resource.get("mimeType"),
                    annotations=resource.get("annotations"),
                    meta=resource.get("_meta"),
                )
                for resource in entry["resources"]
            ),
        )
        for entry in fixture["servers"]
    ]
    msg = RegisterMessage(token="test-token", location_name="lake-house", tools=tools, servers=servers)

    assert json.loads(msg.to_json()) == fixture
    assert RESOURCES_CAPABILITY in fixture["capabilities"]


def test_a_server_without_resources_sends_no_resources_field():
    """Older workers and fixtures see exactly the entry they saw before resources."""
    assert "resources" not in ServerConsoles(server="unifi-network-mcp").to_wire()


def test_parse_resource_read_message():
    msg = parse_message(
        json.dumps(
            {
                "type": "resource_read",
                "call_id": "r-1",
                "uri": "protect://consoles/barn/events/stream",
                "server": "unifi-protect-mcp",
                "timeout_ms": 5000,
            }
        )
    )
    assert msg == ResourceReadMessage(
        call_id="r-1", uri="protect://consoles/barn/events/stream", server="unifi-protect-mcp", timeout_ms=5000
    )


@pytest.mark.parametrize(
    "raw",
    [
        {"type": "resource_read", "call_id": "r-1", "uri": "protect://events/stream"},
        {"type": "resource_read", "call_id": "r-1", "uri": 1, "server": "unifi-protect-mcp"},
        {"type": "resource_read", "call_id": "r-1", "uri": "protect://events/stream", "server": None},
    ],
)
def test_a_resource_read_without_a_text_uri_and_server_is_dropped(raw):
    assert parse_message(json.dumps(raw)) is None


def test_resource_result_serialization():
    ok = json.loads(ResourceResultMessage(call_id="r-1", result={"contents": []}).to_json())
    failed = json.loads(ResourceResultMessage(call_id="r-2", error="Unknown resource").to_json())
    assert ok == {"type": "resource_result", "call_id": "r-1", "result": {"contents": []}}
    assert failed == {"type": "resource_result", "call_id": "r-2", "error": "Unknown resource"}
