"""Console targeting over a real MCP dispatch, with more than one console configured."""

from __future__ import annotations

import inspect
import json
import logging
from unittest.mock import MagicMock, patch

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from unifi_core.targeting import ConsoleIdentity, ConsoleProfile, ConsoleRegistry, Target
from unifi_mcp_shared.console_targeting import (
    ConsoleTargetMissing,
    console_routed,
    current_target,
    set_console_registry,
    set_lone_console,
    targeted,
)
from unifi_mcp_shared.permissioned_tool import create_permissioned_tool
from unifi_mcp_shared.response_serialization import normalize_call_tool_result
from unifi_mcp_shared.strict_dispatch import StrictKwargFastMCP
from unifi_mcp_shared.tool_index import _with_console, get_tool_index

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


def _registry(*handles: str) -> ConsoleRegistry:
    return ConsoleRegistry(
        ConsoleProfile(
            console=handle,
            host=f"10.0.0.{index + 1}",
            identity=ConsoleIdentity(kind="mac", value=f"02:00:00:00:00:{index + 1:02x}"),
            default_site="default",
        )
        for index, handle in enumerate(handles)
    )


@pytest.fixture
def two_consoles():
    registry = _registry("home", "office")
    set_console_registry(registry)
    try:
        yield registry
    finally:
        set_console_registry(None)


def _manifest(tmp_path, tools: dict[str, list[str]]):
    path = tmp_path / "tools_manifest.json"
    path.write_text(
        json.dumps(
            {
                "tools": [
                    {"name": name, "schema": {"input": {"properties": {arg: {} for arg in args}}}}
                    for name, args in tools.items()
                ]
            }
        )
    )
    return path


def _server(tmp_path, calls: list, gates: list | None = None) -> StrictKwargFastMCP:
    manifest = _manifest(tmp_path, {"read_tool": ["name"], "write_tool": ["name", "confirm"]})
    server = StrictKwargFastMCP("targeting-test", tools_manifest_path=manifest)
    checker = MagicMock()
    checker.check.return_value = True

    def gate_provider():
        if gates is not None:
            gates.append(current_target())
        return None

    server.tool = create_permissioned_tool(
        original_tool_decorator=server.tool,
        policy_gate_checker=checker,
        server_prefix="network",
        register_tool_fn=lambda **_: None,
        diagnostics_enabled_fn=lambda: False,
        wrap_tool_fn=lambda func, _name: func,
        logger=logging.getLogger("test-targeting"),
        gate_provider=gate_provider,
    )

    @server.tool(name="read_tool", description="t", annotations=READ_ONLY, permission_action="read")
    async def read_tool(name: str) -> dict:
        target = current_target()
        calls.append(("read", target))
        logging.getLogger("unifi_core.example").warning("login took %d ms", 5)
        if name == "boom" and target.console == "office":
            raise OSError("connect to 198.51.100.9:443 failed")
        return {"success": True, "data": {"name": name, "seen": target.console}}

    @server.tool(
        name="write_tool",
        description="t",
        permission_category="cat",
        permission_action="update",
        risk="none",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False),
    )
    async def write_tool(name: str, confirm: bool = False) -> dict:
        calls.append(("write", current_target(), confirm))
        if not confirm:
            return {"success": True, "requires_confirmation": True, "preview": {"name": name}}
        return {"success": True, "data": {"name": name}}

    return server


async def _call(server, name, arguments) -> dict:
    return normalize_call_tool_result(await server.call_tool(name, arguments))


class TestReads:
    async def test_read_without_a_console_is_refused_before_it_runs(self, tmp_path, two_consoles):
        calls: list = []
        server = _server(tmp_path, calls)
        with pytest.raises(ToolError):
            await _call(server, "read_tool", {"name": "x"})
        assert calls == []

    async def test_read_runs_on_the_named_console_and_says_so(self, tmp_path, two_consoles):
        calls: list = []
        gates: list = []
        server = _server(tmp_path, calls, gates)
        result = await _call(server, "read_tool", {"name": "x", "console": "office"})
        assert calls == [("read", Target("office", "default"))]
        assert gates == [Target("office", "default")]
        assert result["target"] == {"console": "office", "site": "default"}
        assert result["data"]["seen"] == "office"

    async def test_fan_out_runs_on_every_console_and_labels_each(self, tmp_path, two_consoles):
        calls: list = []
        gates: list = []
        server = _server(tmp_path, calls, gates)
        result = await _call(server, "read_tool", {"name": "x", "console": "*"})
        assert [target.console for _, target in calls] == ["home", "office"]
        assert [target.console for target in gates] == ["home", "office"]
        results = result["data"]["results"]
        assert [(entry["console"], entry["data"]["seen"]) for entry in results] == [
            ("home", "home"),
            ("office", "office"),
        ]
        assert (result["data"]["consoles_total"], result["data"]["consoles_succeeded"]) == (2, 2)

    async def test_list_of_consoles_keeps_the_list_shape(self, tmp_path, two_consoles):
        calls: list = []
        server = _server(tmp_path, calls)
        result = await _call(server, "read_tool", {"name": "x", "console": ["office"]})
        assert [entry["console"] for entry in result["data"]["results"]] == ["office"]

    async def test_unknown_console_is_refused_before_it_runs(self, tmp_path, two_consoles):
        calls: list = []
        server = _server(tmp_path, calls)
        with pytest.raises(ToolError):
            await _call(server, "read_tool", {"name": "x", "console": "cabin"})
        assert calls == []

    async def test_no_target_remains_after_the_call(self, tmp_path, two_consoles):
        server = _server(tmp_path, [])
        await _call(server, "read_tool", {"name": "x", "console": "home"})
        assert current_target() is None


class TestWrites:
    async def test_write_cannot_fan_out(self, tmp_path, two_consoles):
        calls: list = []
        server = _server(tmp_path, calls)
        for console in ("*", ["home"], ["home", "office"]):
            with pytest.raises(ToolError):
                await _call(server, "write_tool", {"name": "x", "console": console})
        assert calls == []

    async def test_write_without_a_console_is_refused(self, tmp_path, two_consoles):
        calls: list = []
        server = _server(tmp_path, calls)
        with pytest.raises(ToolError):
            await _call(server, "write_tool", {"name": "x", "confirm": True})
        assert calls == []

    async def test_confirm_needs_a_token_even_in_bypass_mode(self, tmp_path, two_consoles):
        calls: list = []
        server = _server(tmp_path, calls)
        with patch("unifi_mcp_shared.permissioned_tool.resolve_permission_mode", return_value="bypass"):
            result = await _call(server, "write_tool", {"name": "x", "console": "home", "confirm": True})
        assert result["success"] is False
        assert "preview_token" in result["error"]
        assert calls == []

    async def test_preview_on_one_console_cannot_be_confirmed_on_another(self, tmp_path, two_consoles):
        calls: list = []
        server = _server(tmp_path, calls)
        preview = await _call(server, "write_tool", {"name": "x", "console": "home"})
        assert preview["requires_confirmation"] is True
        assert preview["target"] == {"console": "home", "site": "default"}
        token = preview["preview_token"]

        refused = await _call(
            server, "write_tool", {"name": "x", "console": "office", "confirm": True, "preview_token": token}
        )
        assert refused["success"] is False
        assert "different request" in refused["error"]
        assert ("write", Target("office", "default"), True) not in calls

    async def test_preview_then_confirm_on_the_same_console_runs_once(self, tmp_path, two_consoles):
        calls: list = []
        server = _server(tmp_path, calls)
        token = (await _call(server, "write_tool", {"name": "x", "console": "home"}))["preview_token"]
        done = await _call(
            server, "write_tool", {"name": "x", "console": "home", "confirm": True, "preview_token": token}
        )
        assert done["success"] is True and done["target"]["console"] == "home"
        assert calls[-1] == ("write", Target("home", "default"), True)
        again = await _call(
            server, "write_tool", {"name": "x", "console": "home", "confirm": True, "preview_token": token}
        )
        assert again["success"] is False


class TestFanOutFailures:
    async def test_one_console_failing_keeps_the_others_results(self, tmp_path, two_consoles):
        calls: list = []
        server = _server(tmp_path, calls)
        out = await _call(server, "read_tool", {"name": "boom", "console": "*"})
        results = {row["console"]: row for row in out["data"]["results"]}
        assert results["home"]["success"] is True
        assert results["office"] == {
            "console": "office",
            "site": results["office"]["site"],
            "success": False,
            "error": "Failed to run read_tool: OSError",
        }
        assert "198.51.100.9" not in str(out)
        # The same counts the cloud worker reports for a fan-out.
        assert (out["data"]["consoles_total"], out["data"]["consoles_succeeded"]) == (2, 1)


class TestConsoleInLogs:
    async def test_lines_logged_during_a_call_name_its_console(self, tmp_path, two_consoles, caplog):
        server = _server(tmp_path, [])
        with caplog.at_level(logging.WARNING, logger="unifi_core.example"):
            await _call(server, "read_tool", {"name": "x", "console": "*"})
            logging.getLogger("unifi_core.example").warning("outside any call")
        lines = [record.getMessage() for record in caplog.records if record.name == "unifi_core.example"]
        assert lines == ["[console home] login took 5 ms", "[console office] login took 5 ms", "outside any call"]


class TestRegistration:
    def test_a_write_without_confirm_is_refused_with_more_than_one_console(self, tmp_path, two_consoles):
        server = _server(tmp_path, [])
        with pytest.raises(ValueError, match="takes no confirm"):

            @server.tool(
                name="bare_write",
                description="t",
                permission_category="cat",
                permission_action="delete",
                risk="none",
                annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True),
            )
            async def bare_write(name: str) -> dict:
                return {"success": True}

    def test_undeclared_read_tool_is_refused_with_several_consoles(self, two_consoles):
        pt = create_permissioned_tool(
            original_tool_decorator=lambda *a, **k: lambda f: f,
            policy_gate_checker=MagicMock(),
            server_prefix="network",
            register_tool_fn=lambda **_: None,
            diagnostics_enabled_fn=lambda: False,
            wrap_tool_fn=lambda func, _name: func,
            logger=logging.getLogger("test-targeting"),
        )
        with pytest.raises(ValueError, match="permission_action"):

            @pt(name="undeclared", description="t", annotations=READ_ONLY)
            async def undeclared() -> dict:
                return {"success": True}

    def test_registered_schema_and_signature_require_console(self, two_consoles):
        registered: dict = {}
        captured: dict = {}

        def original(*args, **kwargs):
            def decorator(func):
                captured[kwargs["name"]] = func
                return func

            return decorator

        pt = create_permissioned_tool(
            original_tool_decorator=original,
            policy_gate_checker=MagicMock(),
            server_prefix="network",
            register_tool_fn=lambda **kw: registered.setdefault(kw["name"], kw),
            diagnostics_enabled_fn=lambda: False,
            wrap_tool_fn=lambda func, _name: func,
            logger=logging.getLogger("test-targeting"),
        )

        @pt(name="r", description="t", annotations=READ_ONLY, permission_action="read")
        async def r(name: str) -> dict:
            return {"success": True}

        schema = registered["r"]["input_schema"]
        assert "console" in schema["required"]
        assert schema["properties"]["console"]["anyOf"][0]["enum"] == ["home", "office", "*"]
        parameter = inspect.signature(captured["r"]).parameters["console"]
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
        assert parameter.default is inspect.Parameter.empty

    def test_one_console_adds_nothing(self):
        set_console_registry(_registry("home"))
        try:
            captured: dict = {}

            def original(*args, **kwargs):
                def decorator(func):
                    captured[kwargs["name"]] = func
                    return func

                return decorator

            pt = create_permissioned_tool(
                original_tool_decorator=original,
                policy_gate_checker=MagicMock(),
                server_prefix="network",
                register_tool_fn=lambda **_: None,
                diagnostics_enabled_fn=lambda: False,
                wrap_tool_fn=lambda func, _name: func,
                logger=logging.getLogger("test-targeting"),
            )

            @pt(name="r", description="t", annotations=READ_ONLY)
            async def r(name: str) -> dict:
                return {"success": True}

            assert "console" not in inspect.signature(captured["r"]).parameters
        finally:
            set_console_registry(None)


class TestStrictDispatch:
    async def test_unmanifested_tool_is_refused_with_several_consoles(self, tmp_path, two_consoles):
        server = _server(tmp_path, [])

        @server.tool(name="extra_tool", description="t", annotations=READ_ONLY, permission_action="read")
        async def extra_tool() -> dict:
            return {"success": True}

        with pytest.raises(ToolError, match="manifest"):
            await _call(server, "extra_tool", {"console": "home"})


class TestConsoleRouted:
    def test_single_console_is_a_plain_object(self):
        built = console_routed(_registry("home"), lambda profile: {"host": profile.host}, label="thing")
        assert built == {"host": "10.0.0.1"}

    def test_routes_by_the_current_target_and_builds_once(self):
        builds: list[str] = []

        class Manager:
            def __init__(self, profile):
                builds.append(profile.console)
                self.host = profile.host

        routed = console_routed(_registry("home", "office"), Manager, label="manager")
        with targeted(Target("office")):
            assert routed.host == "10.0.0.2"
        with targeted(Target("home")):
            assert routed.host == "10.0.0.1"
        with targeted(Target("office")):
            assert routed.host == "10.0.0.2"
        assert builds == ["office", "home"]

    def test_use_outside_a_targeted_call_raises(self):
        routed = console_routed(_registry("home", "office"), lambda profile: profile, label="manager")
        with pytest.raises(ConsoleTargetMissing):
            _ = routed.host


class TestLazyIndex:
    def test_index_entries_gain_console_and_writes_gain_a_token(self, two_consoles):
        read = {"name": "r", "permission_action": "read", "schema": {"input": {"properties": {"name": {}}}}}
        write = {
            "name": "w",
            "permission_action": "update",
            "risk": "none",
            "schema": {"input": {"properties": {"name": {}, "confirm": {}}}},
        }
        meta = {"name": "unifi_execute", "schema": {"input": {"properties": {"tool": {}}}}}
        read_entry, write_entry, meta_entry = (_with_console(tool) for tool in (read, write, meta))
        assert "console" in read_entry["schema"]["input"]["required"]
        assert set(write_entry["schema"]["input"]["properties"]) >= {"console", "preview_token"}
        assert write_entry["schema"]["input"]["properties"]["console"]["enum"] == ["home", "office"]
        assert meta_entry is meta


class TestPublishedConsoles:
    """The index lists a multi-console server's consoles so a gateway can route to them."""

    @pytest.mark.parametrize("mode", ["eager", "lazy"])
    def test_multi_console_index_lists_handles_identities_and_sites_only(self, tmp_path, two_consoles, mode):
        manifest = _manifest(tmp_path, {"r": ["name"]})
        index = get_tool_index(registration_mode=mode, manifest_path=manifest, name="r")
        assert index["consoles"] == [
            {"console": "home", "identity": "mac:02:00:00:00:00:01", "default_site": "default"},
            {"console": "office", "identity": "mac:02:00:00:00:00:02", "default_site": "default"},
        ]
        assert "10.0.0." not in json.dumps(index)

    @pytest.mark.parametrize("configured", [None, "home"])
    def test_one_unnamed_console_publishes_nothing(self, configured):
        set_console_registry(_registry(configured) if configured else None)
        try:
            assert "consoles" not in get_tool_index(registration_mode="eager")
        finally:
            set_console_registry(None)

    def test_one_named_console_with_an_identity_is_published(self):
        set_lone_console("home", "mac:02:00:00:00:00:01", "default")
        try:
            index = get_tool_index(registration_mode="eager")
        finally:
            set_lone_console(None)
        assert index["consoles"] == [
            {"console": "home", "identity": "mac:02:00:00:00:00:01", "default_site": "default"}
        ]
