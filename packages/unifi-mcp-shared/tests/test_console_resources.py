"""Resources addressed by console: one registration, Core's rules, no I/O on a refused read."""

from __future__ import annotations

import json

import pytest
from mcp.client import Client
from mcp.shared.exceptions import MCPError
from unifi_core.targeting import ConsoleIdentity, ConsoleProfile, ConsoleRegistry, Target
from unifi_mcp_shared.console_resources import console_resource, resource_uri_for_call
from unifi_mcp_shared.console_targeting import console_routed, current_target, set_console_registry, targeted
from unifi_mcp_shared.server import UniFiMCPServer


def _registry(*handles: str) -> ConsoleRegistry:
    return ConsoleRegistry(
        ConsoleProfile(
            console=handle,
            host=f"192.0.2.{index + 1}",
            identity=ConsoleIdentity(kind="mac", value=f"02:00:00:00:00:{index + 1:02x}"),
            default_site="default",
        )
        for index, handle in enumerate(handles)
    )


class _Cameras:
    def __init__(self, console: str, calls: list[str]) -> None:
        self.console = console
        self.calls = calls

    async def snapshot(self, camera_id: str) -> bytes:
        self.calls.append(f"{self.console}:snapshot:{camera_id}")
        return f"JPEG {self.console} {camera_id}".encode()

    def events(self) -> list[dict]:
        self.calls.append(f"{self.console}:events")
        return [{"console": self.console}]


def _server(registry: ConsoleRegistry, calls: list[str]) -> UniFiMCPServer:
    set_console_registry(registry)
    if registry.mode == "single":
        cameras = _Cameras(registry.only().console, calls)
    else:
        cameras = console_routed(registry, lambda profile: _Cameras(profile.console, calls), label="cameras")
    server = UniFiMCPServer("resources-test", version="0")

    @console_resource(server, "protect://events/stream", name="Event Stream", mime_type="application/json")
    async def events() -> str:
        return json.dumps(cameras.events())

    @console_resource(server, "protect://cameras/{camera_id}/snapshot", name="Snapshot", mime_type="image/jpeg")
    async def snapshot(camera_id: str) -> bytes:
        return await cameras.snapshot(camera_id)

    return server


@pytest.fixture(autouse=True)
def _no_registry_left_behind():
    yield
    set_console_registry(None)


async def test_one_console_keeps_its_uris_exactly():
    calls: list[str] = []
    async with Client(_server(_registry("barn"), calls)) as client:
        listed = await client.list_resources()
        templates = await client.list_resource_templates()
        assert [str(r.uri) for r in listed.resources] == ["protect://events/stream"]
        assert [t.uri_template for t in templates.resource_templates] == ["protect://cameras/{camera_id}/snapshot"]
        result = await client.read_resource("protect://events/stream")
    assert json.loads(result.contents[0].text) == [{"console": "barn"}]


async def test_several_consoles_list_each_fixed_resource_and_one_template_per_resource():
    async with Client(_server(_registry("barn", "lake"), [])) as client:
        listed = await client.list_resources()
        templates = await client.list_resource_templates()
    assert [str(r.uri) for r in listed.resources] == [
        "protect://consoles/barn/events/stream",
        "protect://consoles/lake/events/stream",
    ]
    assert sorted(t.uri_template for t in templates.resource_templates) == [
        "protect://consoles/{console}/cameras/{camera_id}/snapshot",
        "protect://consoles/{console}/events/stream",
    ]


async def test_a_read_reaches_the_console_its_uri_names_and_no_other():
    calls: list[str] = []
    async with Client(_server(_registry("barn", "lake"), calls)) as client:
        events = await client.read_resource("protect://consoles/lake/events/stream")
        await client.read_resource("protect://consoles/barn/cameras/cam-1/snapshot")
    assert json.loads(events.contents[0].text) == [{"console": "lake"}]
    assert calls == ["lake:events", "barn:snapshot:cam-1"]
    assert current_target() is None


@pytest.mark.parametrize(
    ("uri", "refused"),
    [
        ("protect://consoles/attic/events/stream", "unknown_console"),
        ("protect://consoles/*/events/stream", "invalid_target"),
        ("protect://consoles/attic/cameras/cam-1/snapshot", "unknown_console"),
        ("protect://consoles/*/cameras/cam-1/snapshot", "invalid_target"),
    ],
)
async def test_a_refused_read_names_its_code_and_sends_nothing(uri: str, refused: str):
    calls: list[str] = []
    async with Client(_server(_registry("barn", "lake"), calls)) as client:
        with pytest.raises(MCPError) as error:
            await client.read_resource(uri)
    assert f"(refused: {refused})" in str(error.value)
    assert calls == []


@pytest.mark.parametrize("uri", ["protect://events/stream", "protect://cameras/cam-1/snapshot"])
async def test_a_uri_naming_no_console_is_refused_with_several(uri: str):
    calls: list[str] = []
    async with Client(_server(_registry("barn", "lake"), calls)) as client:
        with pytest.raises(MCPError) as error:
            await client.read_resource(uri)
    assert "(refused: target_required)" in str(error.value)
    assert "configured consoles: barn, lake" in str(error.value)
    assert calls == []


async def test_a_resource_missing_on_a_named_console_is_not_found_not_refused():
    async with Client(_server(_registry("barn", "lake"), [])) as client:
        with pytest.raises(MCPError) as error:
            await client.read_resource("protect://consoles/lake/nothing/here")
    assert "refused" not in str(error.value)
    assert "Unknown resource" in str(error.value)


async def test_with_one_console_an_unknown_uri_is_not_found():
    async with Client(_server(_registry("barn"), [])) as client:
        with pytest.raises(MCPError) as error:
            await client.read_resource("protect://nothing/here")
    assert "refused" not in str(error.value)


def test_a_tool_result_hands_out_the_uri_for_its_own_console():
    set_console_registry(_registry("barn", "lake"))
    assert resource_uri_for_call("protect://events/stream") == "protect://events/stream"
    with targeted(_target("lake")):
        assert resource_uri_for_call("protect://events/stream") == "protect://consoles/lake/events/stream"


def test_with_one_console_a_tool_result_uri_is_unchanged():
    set_console_registry(_registry("barn"))
    with targeted(_target("barn")):
        assert resource_uri_for_call("protect://events/stream") == "protect://events/stream"


@pytest.mark.parametrize("handles", [("barn",), ("barn", "lake")])
@pytest.mark.parametrize("uri", ["protect://{console}/x", "protect://consoles/barn/x", "not a uri"])
def test_a_resource_cannot_claim_the_console_variable_or_segment(handles: tuple[str, ...], uri: str):
    set_console_registry(_registry(*handles))
    server = UniFiMCPServer("resources-test", version="0")
    with pytest.raises(ValueError):
        console_resource(server, uri, name="x")


@pytest.mark.parametrize("handles", [("barn",), ("barn", "lake")])
async def test_ordinary_path_text_and_similar_variable_names_are_allowed(handles: tuple[str, ...]):
    set_console_registry(_registry(*handles))
    server = UniFiMCPServer("resources-test", version="0")

    @console_resource(server, "protect://console/status", name="Status")
    async def status() -> str:
        return "ok"

    @console_resource(server, "protect://devices/{console_id}/state", name="State")
    async def state(console_id: str) -> str:
        return console_id

    prefix = "" if len(handles) == 1 else "consoles/barn/"
    async with Client(server) as client:
        read_status = await client.read_resource(f"protect://{prefix}console/status")
        read_state = await client.read_resource(f"protect://{prefix}devices/d1/state")
    assert read_status.contents[0].text == "ok"
    assert read_state.contents[0].text == "d1"


def _target(handle: str) -> Target:
    return Target(console=handle, site="default")
