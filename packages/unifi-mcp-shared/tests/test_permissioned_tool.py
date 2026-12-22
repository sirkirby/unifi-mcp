"""Tests for the shared permissioned_tool factory."""

import asyncio
import inspect
import json
import logging
from typing import Annotated, Any, Callable, Literal
from unittest.mock import MagicMock, patch

import pytest
from mcp.server.mcpserver import MCPServer as FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field
from unifi_mcp_shared.output_schema import (
    UniFiToolResponse,
    get_unifi_tool_response_output_schema,
)
from unifi_mcp_shared.permissioned_tool import (
    _infer_input_schema,
    create_import_time_tool_decorator,
    create_permissioned_tool,
)

READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)


def _without_titles(schema: Any) -> Any:
    if isinstance(schema, dict):
        return {key: _without_titles(value) for key, value in schema.items() if key != "title"}
    return [_without_titles(item) for item in schema] if isinstance(schema, list) else schema


@pytest.fixture
def mock_deps():
    """Create mock dependencies for the factory."""
    registered_tools = {}
    mcp_registered = {}
    mcp_tool_kwargs = {}

    def fake_register(
        name,
        title=None,
        description="",
        input_schema=None,
        output_schema=None,
        auth_method="local_only",
        annotations=None,
        permission_category=None,
        permission_action=None,
    ):
        registered_tools[name] = {
            "title": title,
            "description": description,
            "input_schema": input_schema,
            "output_schema": output_schema,
            "auth_method": auth_method,
            "annotations": annotations,
            "permission_category": permission_category,
            "permission_action": permission_action,
        }

    def fake_tool_decorator(*args, **kwargs):
        """Decorator that captures the wrapped function for testing."""

        def decorator(func):
            name = kwargs.get("name") or (args[0] if args else getattr(func, "__name__", "<unknown>"))
            mcp_registered[name] = func
            mcp_tool_kwargs[name] = kwargs.copy()
            return func

        return decorator

    checker = MagicMock()
    checker.check = MagicMock(return_value=True)
    checker.denial_message = MagicMock(
        return_value="Delete is disabled by policy for cat. Set UNIFI_POLICY_NETWORK_CAT_DELETE=true to enable."
    )

    return {
        "original_tool_decorator": fake_tool_decorator,
        "policy_gate_checker": checker,
        "server_prefix": "NETWORK",
        "register_tool_fn": fake_register,
        "diagnostics_enabled_fn": lambda: False,
        "wrap_tool_fn": lambda func, name: func,
        "logger": logging.getLogger("test"),
        "registered_tools": registered_tools,
        "mcp_registered": mcp_registered,
        "mcp_tool_kwargs": mcp_tool_kwargs,
    }


def _create_pt(mock_deps):
    """Helper to create a permissioned_tool from mock deps."""
    return create_permissioned_tool(
        original_tool_decorator=mock_deps["original_tool_decorator"],
        policy_gate_checker=mock_deps["policy_gate_checker"],
        server_prefix=mock_deps["server_prefix"],
        register_tool_fn=mock_deps["register_tool_fn"],
        diagnostics_enabled_fn=mock_deps["diagnostics_enabled_fn"],
        wrap_tool_fn=mock_deps["wrap_tool_fn"],
        logger=mock_deps["logger"],
    )


class TestCreatePermissionedTool:
    """Tests for create_permissioned_tool factory."""

    def test_registers_tool_without_permissions(self, mock_deps):
        pt = _create_pt(mock_deps)

        @pt(name="test_tool", description="A test", annotations=READ_ONLY)
        async def test_tool():
            return {"success": True}

        assert "test_tool" in mock_deps["registered_tools"]
        # Also registered with MCP (fast path)
        assert "test_tool" in mock_deps["mcp_registered"]

    def test_registers_tool_with_permission_allowed(self, mock_deps):
        mock_deps["policy_gate_checker"].check.return_value = True
        pt = _create_pt(mock_deps)

        @pt(name="perm_tool", description="test", permission_category="cat", permission_action="read")
        async def perm_tool():
            return {"success": True}

        assert "perm_tool" in mock_deps["registered_tools"]
        # Always registered with MCP now
        assert "perm_tool" in mock_deps["mcp_registered"]

    def test_always_registers_with_mcp(self, mock_deps):
        """Even when policy gate would deny, tool IS registered with MCP."""
        mock_deps["policy_gate_checker"].check.return_value = False
        pt = _create_pt(mock_deps)

        @pt(name="denied_tool", description="test", permission_category="cat", permission_action="delete")
        async def denied_tool():
            return {"success": True}

        # Registered in tool index
        assert "denied_tool" in mock_deps["registered_tools"]
        assert mock_deps["registered_tools"]["denied_tool"]["permission_category"] == "cat"
        assert mock_deps["registered_tools"]["denied_tool"]["permission_action"] == "delete"
        # NOW also registered with MCP (the key change from old behavior)
        assert "denied_tool" in mock_deps["mcp_registered"]

    def test_passes_permission_metadata_to_register(self, mock_deps):
        mock_deps["policy_gate_checker"].check.return_value = True
        pt = _create_pt(mock_deps)

        @pt(name="perm_tool", description="test", permission_category="networks", permission_action="update")
        async def perm_tool():
            return {"success": True}

        assert mock_deps["registered_tools"]["perm_tool"]["permission_category"] == "networks"
        assert mock_deps["registered_tools"]["perm_tool"]["permission_action"] == "update"

    @pytest.mark.parametrize(
        ("permission_category", "permission_action"),
        [(None, None), ("clients", "read")],
        ids=["non-permissioned", "permissioned"],
    )
    def test_copies_declared_annotations_to_registry(self, mock_deps, permission_category, permission_action):
        pt = _create_pt(mock_deps)
        annotations = ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )

        @pt(
            name="annotated_tool",
            description="test",
            annotations=annotations,
            permission_category=permission_category,
            permission_action=permission_action,
        )
        async def annotated_tool():
            return {"success": True}

        assert mock_deps["registered_tools"]["annotated_tool"]["annotations"] == {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        }

    def test_absent_annotations_remain_absent_in_registry(self, mock_deps):
        pt = _create_pt(mock_deps)

        @pt(name="unannotated_tool", description="test", permission_category="cat", permission_action="read")
        async def unannotated_tool():
            return {"success": True}

        assert mock_deps["registered_tools"]["unannotated_tool"]["annotations"] is None

    def test_registers_default_output_schema_for_standard_tools(self, mock_deps):
        pt = _create_pt(mock_deps)

        @pt(name="schema_tool", description="test", annotations=READ_ONLY)
        async def schema_tool():
            return {"success": True, "data": {"id": "abc"}}

        schema = mock_deps["registered_tools"]["schema_tool"]["output_schema"]
        assert schema == get_unifi_tool_response_output_schema()
        assert set(schema["properties"]) >= {"success", "data", "error", "requires_confirmation", "preview"}

    def test_generates_title_metadata_from_tool_name(self, mock_deps):
        pt = _create_pt(mock_deps)

        @pt(name="unifi_list_clients", description="test", annotations=READ_ONLY)
        async def list_clients():
            return {"success": True}

        assert mock_deps["registered_tools"]["unifi_list_clients"]["title"] == "List Clients"
        assert mock_deps["mcp_tool_kwargs"]["unifi_list_clients"]["title"] == "List Clients"

    def test_preserves_explicit_title_metadata(self, mock_deps):
        pt = _create_pt(mock_deps)

        @pt(name="unifi_tool_index", title="UniFi Tool Index", description="test", annotations=READ_ONLY)
        async def tool_index():
            return {"tools": []}

        assert mock_deps["registered_tools"]["unifi_tool_index"]["title"] == "UniFi Tool Index"
        assert mock_deps["mcp_tool_kwargs"]["unifi_tool_index"]["title"] == "UniFi Tool Index"

    def test_preserves_explicit_output_schema_for_tool_index_metadata(self, mock_deps):
        pt = _create_pt(mock_deps)
        custom_schema = {
            "type": "object",
            "properties": {
                "loaded": {"type": "array", "items": {"type": "string"}},
                "errors": {"type": "array"},
            },
        }

        @pt(name="custom_schema_tool", description="test", output_schema=custom_schema, annotations=READ_ONLY)
        async def custom_schema_tool():
            return {"loaded": ["a"], "errors": []}

        assert mock_deps["registered_tools"]["custom_schema_tool"]["output_schema"] == custom_schema

    def test_mcp_registration_enables_structured_output_with_response_model(self, mock_deps):
        pt = _create_pt(mock_deps)

        @pt(name="structured_schema_tool", description="test", annotations=READ_ONLY)
        async def structured_schema_tool():
            return {"success": True}

        assert mock_deps["mcp_tool_kwargs"]["structured_schema_tool"]["structured_output"] is True
        signature = inspect.signature(mock_deps["mcp_registered"]["structured_schema_tool"])
        assert signature.return_annotation is UniFiToolResponse

    @pytest.mark.asyncio
    async def test_fastmcp_exposes_output_schema_and_structured_content(self, mock_deps):
        server = FastMCP("test")
        mock_deps = {
            **mock_deps,
            "original_tool_decorator": server.tool,
        }
        pt = _create_pt(mock_deps)

        @pt(name="fastmcp_schema_tool", description="test", annotations=READ_ONLY)
        async def fastmcp_schema_tool():
            return {"success": True, "data": {"id": "abc"}}

        tools = await server.list_tools()
        tool = next(t for t in tools if t.name == "fastmcp_schema_tool")
        assert tool.title == "FastMCP Schema Tool"
        # SDK releases differ in whether they add generated titles to a schema.
        assert _without_titles(tool.output_schema) == _without_titles(get_unifi_tool_response_output_schema())

        result = await server.call_tool("fastmcp_schema_tool", {})
        assert result.content[0].type == "text"
        assert json.loads(result.content[0].text) == {"success": True, "data": {"id": "abc"}}
        assert result.structured_content == {"success": True, "data": {"id": "abc"}}

    @pytest.mark.asyncio
    async def test_fastmcp_keeps_unknown_mutation_outcome(self, mock_deps):
        server = FastMCP("test")
        mock_deps = {
            **mock_deps,
            "original_tool_decorator": server.tool,
        }
        pt = _create_pt(mock_deps)

        @pt(name="unverified_write_tool", description="test", permission_category="cat", permission_action="update")
        async def unverified_write_tool():
            return {"success": False, "mutation_applied": None, "error": "write sent but not verified", "data": None}

        result = await server.call_tool("unverified_write_tool", {})
        assert result.structured_content == {
            "success": False,
            "mutation_applied": None,
            "error": "write sent but not verified",
        }
        assert json.loads(result.content[0].text)["mutation_applied"] is None

    def test_uses_function_name_when_no_name_given(self, mock_deps):
        pt = _create_pt(mock_deps)

        @pt(description="test", annotations=READ_ONLY)
        async def my_auto_named_tool():
            return {}

        assert "my_auto_named_tool" in mock_deps["registered_tools"]

    def test_policy_gate_denial_at_call_time(self, mock_deps):
        """When policy gate denies, the wrapped function returns error dict."""
        mock_deps["policy_gate_checker"].check.return_value = False
        mock_deps[
            "policy_gate_checker"
        ].denial_message.return_value = (
            "Delete is disabled by policy for cat. Set UNIFI_POLICY_NETWORK_CAT_DELETE=true to enable."
        )
        pt = _create_pt(mock_deps)

        @pt(name="denied_tool", description="test", permission_category="cat", permission_action="delete")
        async def denied_tool():
            return {"success": True}

        # Call the wrapped function — should get denial
        result = asyncio.run(mock_deps["mcp_registered"]["denied_tool"]())
        assert result["success"] is False
        assert "disabled by policy" in result["error"]

    def test_bypass_mode_injects_confirm_true(self, mock_deps):
        """In bypass mode, confirm=True is injected for mutation tools."""
        mock_deps["policy_gate_checker"].check.return_value = True
        pt = _create_pt(mock_deps)

        received_kwargs = {}

        @pt(name="mut_tool", description="test", permission_category="cat", permission_action="create")
        async def mut_tool(name: str, confirm: bool = False):
            received_kwargs.update({"confirm": confirm, "name": name})
            return {"success": True}

        with patch("unifi_mcp_shared.permissioned_tool.resolve_permission_mode", return_value="bypass"):
            result = asyncio.run(mock_deps["mcp_registered"]["mut_tool"](name="test"))

        assert result == {"success": True}
        assert received_kwargs["confirm"] is True

    def test_bypass_mode_respects_explicit_confirm_false(self, mock_deps):
        """In bypass mode, explicit confirm=False from caller is NOT overridden."""
        mock_deps["policy_gate_checker"].check.return_value = True
        pt = _create_pt(mock_deps)

        received_kwargs = {}

        @pt(name="mut_tool", description="test", permission_category="cat", permission_action="create")
        async def mut_tool(name: str, confirm: bool = False):
            received_kwargs.update({"confirm": confirm, "name": name})
            return {"success": True}

        with patch("unifi_mcp_shared.permissioned_tool.resolve_permission_mode", return_value="bypass"):
            result = asyncio.run(mock_deps["mcp_registered"]["mut_tool"](name="test", confirm=False))

        assert result == {"success": True}
        assert received_kwargs["confirm"] is False  # Explicit False preserved

    def test_confirm_mode_does_not_inject(self, mock_deps):
        """In confirm mode, confirm is NOT modified."""
        mock_deps["policy_gate_checker"].check.return_value = True
        pt = _create_pt(mock_deps)

        received_kwargs = {}

        @pt(name="mut_tool", description="test", permission_category="cat", permission_action="create")
        async def mut_tool(name: str, confirm: bool = False):
            received_kwargs.update({"confirm": confirm, "name": name})
            return {"success": True}

        with patch("unifi_mcp_shared.permissioned_tool.resolve_permission_mode", return_value="confirm"):
            result = asyncio.run(mock_deps["mcp_registered"]["mut_tool"](name="test"))

        assert result == {"success": True}
        assert received_kwargs["confirm"] is False

    def test_read_action_skips_bypass_injection(self, mock_deps):
        """Read tools don't get confirm injected even in bypass mode."""
        mock_deps["policy_gate_checker"].check.return_value = True
        pt = _create_pt(mock_deps)

        received_kwargs = {}

        @pt(name="read_tool", description="test", permission_category="cat", permission_action="read")
        async def read_tool(confirm: bool = False):
            received_kwargs["confirm"] = confirm
            return {"success": True}

        with patch("unifi_mcp_shared.permissioned_tool.resolve_permission_mode", return_value="bypass"):
            result = asyncio.run(mock_deps["mcp_registered"]["read_tool"]())

        assert result == {"success": True}
        assert received_kwargs["confirm"] is False

    def test_fast_path_no_wrapper_for_unpermissioned_tools(self, mock_deps):
        """Tools without permission_category/action go through fast path (no wrapper)."""
        pt = _create_pt(mock_deps)

        @pt(name="simple_tool", description="test", annotations=READ_ONLY)
        async def simple_tool():
            return {"success": True}

        # Fast path: function registered directly (no policy gate wrapper)
        # policy_gate_checker should NOT have been called
        mock_deps["policy_gate_checker"].check.assert_not_called()

    def test_diagnostics_wrapping_applied(self, mock_deps):
        """When diagnostics enabled, wrap_tool_fn is applied to gated function."""
        mock_deps["diagnostics_enabled_fn"] = lambda: True
        wrap_calls = []

        def tracking_wrap(func, name):
            wrap_calls.append(name)
            return func

        mock_deps["wrap_tool_fn"] = tracking_wrap
        mock_deps["policy_gate_checker"].check.return_value = True
        pt = _create_pt(mock_deps)

        @pt(name="diag_tool", description="test", permission_category="cat", permission_action="read")
        async def diag_tool():
            return {"success": True}

        assert "diag_tool" in wrap_calls

    def test_diagnostics_wrapping_applied_fast_path(self, mock_deps):
        """When diagnostics enabled, wrap_tool_fn is also applied on the fast path (no permissions)."""
        mock_deps["diagnostics_enabled_fn"] = lambda: True
        wrap_calls = []

        def tracking_wrap(func, name):
            wrap_calls.append(name)
            return func

        mock_deps["wrap_tool_fn"] = tracking_wrap
        pt = _create_pt(mock_deps)

        @pt(name="simple_tool", description="test", annotations=READ_ONLY)
        async def simple_tool():
            return {"success": True}

        assert "simple_tool" in wrap_calls


class TestRegistrationRequiresPolicyCheck:
    """A tool with no permission_action is never policy-checked, so it must be read-only."""

    @pytest.mark.parametrize(
        "annotations",
        [
            None,
            ToolAnnotations(openWorldHint=False),
            ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False),
        ],
        ids=["absent", "no-read-only-hint", "read-only-false"],
    )
    def test_rejects_ungated_tool_not_annotated_read_only(self, mock_deps, annotations):
        pt = _create_pt(mock_deps)

        with pytest.raises(ValueError, match="'mutating_tool' is not annotated readOnlyHint=True"):

            @pt(name="mutating_tool", description="test", annotations=annotations)
            async def mutating_tool():
                return {"success": True}

        assert "mutating_tool" not in mock_deps["registered_tools"]
        assert "mutating_tool" not in mock_deps["mcp_registered"]

    def test_category_only_is_not_gated(self, mock_deps):
        pt = _create_pt(mock_deps)
        mutating = ToolAnnotations(readOnlyHint=False, openWorldHint=False)

        with pytest.raises(ValueError, match="readOnlyHint=True"):

            @pt(name="half_tool", description="test", annotations=mutating, permission_category="cat")
            async def half_tool():
                return {"success": True}

        @pt(name="half_read_tool", description="test", annotations=READ_ONLY, permission_category="cat")
        async def half_read_tool():
            return {"success": True}

        assert "half_tool" not in mock_deps["mcp_registered"]
        assert mock_deps["registered_tools"]["half_read_tool"].get("permission_action") is None

    @pytest.mark.parametrize(
        "annotations", [ToolAnnotations(readOnlyHint=False), READ_ONLY], ids=["write", "read-only"]
    )
    def test_write_action_without_category_is_refused(self, mock_deps, annotations):
        """A write action with no category is never registered, even on a tool annotated read-only."""
        pt = _create_pt(mock_deps)
        with pytest.raises(ValueError, match="without a permission_category"):

            @pt(name="half_tool", description="test", annotations=annotations, permission_action="delete")
            async def half_tool():
                return {"success": True}

        assert "half_tool" not in mock_deps["mcp_registered"]

    def test_read_action_without_category_registers_on_the_fast_path(self, mock_deps):
        pt = _create_pt(mock_deps)

        @pt(name="read_tool", description="test", annotations=READ_ONLY, permission_action="read")
        async def read_tool():
            return {"success": True}

        assert mock_deps["registered_tools"]["read_tool"]["permission_action"] == "read"

    def test_gated_mutating_tool_registers(self, mock_deps):
        pt = _create_pt(mock_deps)
        annotations = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)

        @pt(
            name="delete_tool",
            description="test",
            annotations=annotations,
            permission_category="cat",
            permission_action="delete",
        )
        async def delete_tool():
            return {"success": True}

        assert "delete_tool" in mock_deps["mcp_registered"]


class TestImportTimeToolDecorator:
    """The stand-in server.tool used before main.py installs permissioned_tool."""

    @pytest.mark.asyncio
    async def test_gated_tool_denies_every_mcp_call(self):
        server = FastMCP("test")
        placeholder = create_import_time_tool_decorator(server.tool, logger=logging.getLogger("test"))
        calls = []

        @placeholder(
            name="delete_tool",
            description="test",
            annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False),
            permission_category="cat",
            permission_action="delete",
            auth="either",
        )
        async def delete_tool(confirm: bool = False) -> dict:
            calls.append(confirm)
            return {"success": True}

        result = await server.call_tool("delete_tool", {"confirm": True})

        assert calls == []
        denied = json.loads(result.content[0].text)
        assert denied["success"] is False
        assert "registered before permissions were initialized" in denied["error"]

    @pytest.mark.asyncio
    async def test_gated_tool_keeps_its_input_schema(self):
        server = FastMCP("test")
        placeholder = create_import_time_tool_decorator(server.tool, logger=logging.getLogger("test"))

        @placeholder(name="update_tool", annotations=READ_ONLY, permission_category="cat", permission_action="read")
        async def update_tool(name: str, confirm: bool = False) -> dict:
            return {"success": True}

        tool = next(t for t in await server.list_tools() if t.name == "update_tool")
        assert set(tool.input_schema["properties"]) == {"name", "confirm"}

    def test_returns_undecorated_function_for_direct_calls(self):
        server = FastMCP("test")
        placeholder = create_import_time_tool_decorator(server.tool, logger=logging.getLogger("test"))

        async def create_tool() -> dict:
            return {"success": True}

        decorated = placeholder(
            name="create_tool",
            annotations=READ_ONLY,
            permission_category="cat",
            permission_action="create",
        )(create_tool)

        assert decorated is create_tool
        assert asyncio.run(decorated()) == {"success": True}

    @pytest.mark.asyncio
    async def test_ungated_read_only_tool_runs(self):
        server = FastMCP("test")
        placeholder = create_import_time_tool_decorator(server.tool, logger=logging.getLogger("test"))

        @placeholder(name="list_tool", annotations=READ_ONLY)
        async def list_tool() -> dict:
            return {"success": True, "data": []}

        result = await server.call_tool("list_tool", {})
        assert json.loads(result.content[0].text) == {"success": True, "data": []}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "permission_kwargs",
        [{}, {"permission_category": "cat", "permission_action": "read"}],
        ids=["ungated", "gated"],
    )
    async def test_accepts_project_level_schema_kwargs(self, permission_kwargs):
        server = FastMCP("test")
        placeholder = create_import_time_tool_decorator(server.tool, logger=logging.getLogger("test"))

        @placeholder(
            name="schema_tool",
            annotations=READ_ONLY,
            input_schema={"type": "object", "properties": {}},
            output_schema={"type": "object"},
            **permission_kwargs,
        )
        async def schema_tool() -> dict:
            return {"success": True}

        assert "schema_tool" in {t.name for t in await server.list_tools()}

    def test_rejects_ungated_tool_not_annotated_read_only(self):
        server = FastMCP("test")
        placeholder = create_import_time_tool_decorator(server.tool, logger=logging.getLogger("test"))

        with pytest.raises(ValueError, match="readOnlyHint=True"):

            @placeholder(name="mutating_tool", annotations=ToolAnnotations(readOnlyHint=False))
            async def mutating_tool() -> dict:
                return {"success": True}


class TestInferInputSchema:
    """Tests for _infer_input_schema."""

    def test_infers_string_param(self):
        async def tool(name: str):
            pass

        schema = _infer_input_schema(tool, "tool", logging.getLogger("test"))
        assert schema["properties"]["name"]["type"] == "string"
        assert "name" in schema.get("required", [])

    def test_infers_int_param(self):
        async def tool(count: int):
            pass

        schema = _infer_input_schema(tool, "tool", logging.getLogger("test"))
        assert schema["properties"]["count"]["type"] == "integer"

    def test_infers_bool_param(self):
        async def tool(flag: bool = False):
            pass

        schema = _infer_input_schema(tool, "tool", logging.getLogger("test"))
        assert schema["properties"]["flag"]["type"] == "boolean"
        assert "flag" not in schema.get("required", [])

    def test_infers_optional_param(self):
        async def tool(name: str | None = None):
            pass

        schema = _infer_input_schema(tool, "tool", logging.getLogger("test"))
        assert schema["properties"]["name"]["type"] == "string"
        assert "name" not in schema.get("required", [])

    def test_skips_self_and_cls(self):
        async def tool(self, name: str):
            pass

        schema = _infer_input_schema(tool, "tool", logging.getLogger("test"))
        assert "self" not in schema["properties"]

    def test_infers_numeric_validation_constraints(self):
        async def tool(
            limit: Annotated[int, Field(ge=1, le=500)],
            ratio: Annotated[float, Field(gt=0, lt=1, multiple_of=0.05)],
        ):
            pass

        schema = _infer_input_schema(tool, "tool", logging.getLogger("test"))

        assert schema["properties"]["limit"] == {
            "type": "integer",
            "minimum": 1,
            "maximum": 500,
        }
        assert schema["properties"]["ratio"] == {
            "type": "number",
            "exclusiveMinimum": 0,
            "exclusiveMaximum": 1,
            "multipleOf": 0.05,
        }

    def test_infers_optional_string_validation_constraints(self):
        async def tool(
            name: Annotated[
                str | None,
                Field(min_length=2, max_length=20, pattern=r"^[a-z]+$"),
            ] = None,
        ):
            pass

        schema = _infer_input_schema(tool, "tool", logging.getLogger("test"))

        assert schema["properties"]["name"] == {
            "type": "string",
            "minLength": 2,
            "maxLength": 20,
            "pattern": "^[a-z]+$",
        }
        assert "name" not in schema.get("required", [])

    def test_infers_collection_validation_constraints(self):
        async def tool(
            items: Annotated[
                list[str],
                Field(min_length=1, max_length=10, json_schema_extra={"uniqueItems": True}),
            ],
            metadata: Annotated[dict[str, str], Field(min_length=1, max_length=5)],
        ):
            pass

        schema = _infer_input_schema(tool, "tool", logging.getLogger("test"))

        assert schema["properties"]["items"] == {
            "type": "array",
            "minItems": 1,
            "maxItems": 10,
            "uniqueItems": True,
        }
        assert schema["properties"]["metadata"] == {
            "type": "object",
            "minProperties": 1,
            "maxProperties": 5,
        }

    def test_infers_literal_choices(self):
        async def tool(
            kind: Annotated[Literal["line", "zone"], Field(description="Kind")],
            window: Annotated[Literal["24h", "7d"] | None, Field(description="Window")] = None,
            mode: Literal["only"] = "only",
        ):
            pass

        schema = _infer_input_schema(tool, "tool", logging.getLogger("test"))

        assert schema["properties"]["kind"] == {"type": "string", "description": "Kind", "enum": ["line", "zone"]}
        assert schema["properties"]["window"] == {"type": "string", "description": "Window", "enum": ["24h", "7d"]}
        assert schema["properties"]["mode"] == {"type": "string", "const": "only"}

    def test_constraint_inference_failure_degrades_per_parameter(self):
        async def tool(
            callback: Callable[[int], int],
            limit: Annotated[int, Field(ge=1)],
        ):
            pass

        schema = _infer_input_schema(tool, "tool", logging.getLogger("test"))

        assert schema["properties"]["callback"] == {"type": "string"}
        assert schema["properties"]["limit"] == {"type": "integer", "minimum": 1}


class TestUniFiToolResponseDump:
    def test_explicit_unknown_mutation_outcome_is_kept(self):
        response = UniFiToolResponse.model_validate({"success": False, "mutation_applied": None, "error": "x"})

        assert response.model_dump() == {"success": False, "mutation_applied": None, "error": "x"}

    def test_known_mutation_outcome_is_kept(self):
        response = UniFiToolResponse.model_validate({"success": False, "mutation_applied": False, "error": "x"})

        assert response.model_dump() == {"success": False, "mutation_applied": False, "error": "x"}

    def test_absent_fields_stay_omitted(self):
        response = UniFiToolResponse.model_validate({"success": True, "data": None, "preview": None})

        assert response.model_dump() == {"success": True}

    def test_caller_can_still_request_every_field(self):
        response = UniFiToolResponse.model_validate({"success": True})

        assert response.model_dump(exclude_none=False)["mutation_applied"] is None
