"""A credential-like value sent to a tool argument never comes back out.

The SDK words an argument-schema failure as ``str(ValidationError)``, which
quotes the submitted value; a Core model validated in the tool body would do
the same in its traceback. Each case reads the protocol response, the captured
log and the raised exception chain.
"""

from __future__ import annotations

import importlib
import inspect
import logging
import pkgutil
import traceback

import pytest
import unifi_mcp_shared
from mcp.client import Client
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel
from unifi_core.core_model import CoreModel
from unifi_mcp_shared.server import UniFiMCPServer

SECRET = "Hunter2-credential-7f3a9c"


class _PortSetting(CoreModel):
    port: int


def _server() -> UniFiMCPServer:
    server = UniFiMCPServer("value-free-test", version="1.0.0")

    @server.tool(name="set_port")
    async def set_port(port: int, label: str = "") -> dict:
        return {"success": True, "port": port}

    @server.tool(name="apply_setting")
    async def apply_setting(setting: dict) -> dict:
        return {"success": True, "port": _PortSetting(**setting).port}

    return server


def _chain_text(error: BaseException) -> str:
    return "".join(traceback.format_exception(error))


@pytest.mark.parametrize(
    ("tool", "arguments", "field"),
    [("set_port", {"port": SECRET}, "port"), ("apply_setting", {"setting": {"port": SECRET}}, None)],
    ids=["argument-schema", "core-model-in-body"],
)
async def test_protocol_response_and_log_never_carry_the_value(caplog, tool, arguments, field):
    caplog.set_level(logging.DEBUG)
    async with Client(_server()) as client:
        result = await client.call_tool(tool, arguments)

    text = " ".join(getattr(item, "text", "") for item in result.content)
    assert result.is_error is True
    assert SECRET not in text
    assert SECRET not in caplog.text
    if field:
        assert text == f"Error executing tool {tool}: invalid arguments: {field}: " + (
            "Input should be a valid integer, unable to parse string as an integer"
        )
    else:
        # A crash in the body: fixed text to the caller, the traceback to the log.
        assert text == f"Error executing tool {tool}"
        crashes = [record for record in caplog.records if record.exc_info]
        assert crashes and "_PortSetting" in caplog.text


async def test_raised_tool_error_carries_no_chained_validation_error():
    with pytest.raises(ToolError) as raised:
        await _server().call_tool("set_port", {"port": SECRET})

    assert raised.value.__cause__ is None and raised.value.__context__ is None
    assert SECRET not in _chain_text(raised.value)
    assert "port" in str(raised.value)


async def test_other_tool_errors_pass_through_unchanged():
    server = _server()

    @server.tool(name="refuse")
    async def refuse() -> dict:
        raise ToolError("refused on purpose")

    with pytest.raises(ToolError, match="refused on purpose") as raised:
        await server.call_tool("refuse", {})
    assert isinstance(raised.value.__cause__, ToolError)


def test_every_shared_model_inherits_core_model():
    models = []
    for info in pkgutil.walk_packages(unifi_mcp_shared.__path__, "unifi_mcp_shared."):
        module = importlib.import_module(info.name)
        models += [
            obj
            for _, obj in inspect.getmembers(module, inspect.isclass)
            if issubclass(obj, BaseModel) and obj.__module__ == info.name
        ]
    assert models
    assert [m.__qualname__ for m in models if not issubclass(m, CoreModel)] == []
