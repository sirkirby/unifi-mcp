"""Every server as a process: a program that prints the login runs when the login is needed, and only then.

Site Manager has one address, in the cloud, so only the case that sends nothing runs for it here.
"""

import asyncio
import json
import sys
import threading

import pytest
from fake_controller import FAKE_PASSWORD, FakeController, closed_port, run_stdio_server, tool_payload

SERVERS = {
    "network": ("network", "unifi_read", {"tool": "unifi_list_clients", "arguments": {}}),
    "protect": ("protect", "protect_read", {"tool": "protect_list_cameras", "arguments": {}}),
    "access": ("access", "access_read", {"tool": "access_list_doors", "arguments": {}}),
    "innerspace": ("access", "innerspace_get_status", {}),
    "drive": ("access", "drive_read", {"tool": "drive_get_storage_usage", "arguments": {}}),
}


@pytest.fixture(params=SERVERS)
def server(request, tmp_path):
    """A running fake console and what starts the server against it."""
    product, tool, arguments = SERVERS[request.param]
    loop, console, port = asyncio.new_event_loop(), None, closed_port()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    async def start():
        nonlocal console
        console = FakeController(product)
        console.password = FAKE_PASSWORD
        await console.start(port, tmp_path)

    asyncio.run_coroutine_threadsafe(start(), loop).result(30)
    ran = tmp_path / "ran.jsonl"
    helper = tmp_path / "helper.py"
    helper.write_text(
        "import json, time\n"
        f"open({str(ran)!r}, 'a').write(json.dumps(time.time()) + '\\n')\n"
        f"print({FAKE_PASSWORD!r})\n",
        encoding="utf-8",
    )

    def run(**settings):
        prefix = request.param.upper()
        result = run_stdio_server(
            tmp_path,
            module=f"unifi_{request.param}_mcp",
            env_prefix=prefix,
            port=port,
            tool=tool,
            arguments=arguments,
            wait_seconds=15,
            ready_marker="Starting FastMCP stdio server",
            before_call=0.5,
            settings={
                f"UNIFI_{prefix}_PASSWORD": "",
                f"UNIFI_{prefix}_PASSWORD_COMMAND": f"{sys.executable} {helper}",
                "UNIFI_CONTROLLER_TYPE": "direct",
                **settings,
            },
        )
        times = [json.loads(line) for line in ran.read_text().splitlines()] if ran.exists() else []
        return result, times

    yield request.param, console, run
    asyncio.run_coroutine_threadsafe(console.close(), loop).result(30)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(10)


def test_the_program_runs_with_the_first_tool_call(server):
    _name, console, run = server
    result, ran = run(UNIFI_DEFER_CONTROLLER_INIT="true")
    assert len(ran) == 1 and ran[0] >= result["called_at"], (result["call"], result["stderr"][-2000:])
    assert console.logins
    assert FAKE_PASSWORD not in result["stderr"]


def test_the_program_runs_at_startup_unless_told_otherwise(server):
    _name, console, run = server
    result, ran = run()
    assert len(ran) == 1 and ran[0] < result["called_at"], (result["call"], result["stderr"][-2000:])
    assert console.logins


def test_a_program_that_fails_is_named_in_the_answer_and_the_server_goes_on(server, tmp_path):
    _name, console, run = server
    (tmp_path / "helper.py").write_text("raise SystemExit(3)\n", encoding="utf-8")
    result, _ran = run(UNIFI_DEFER_CONTROLLER_INIT="true")
    said = json.dumps(tool_payload(result["call"]))
    assert "PASSWORD_COMMAND" in said and "exited with status 3" in said, said
    assert console.logins == 0


def test_site_manager_runs_its_program_with_the_first_call_too(tmp_path):
    ran, helper = tmp_path / "ran.jsonl", tmp_path / "helper.py"
    helper.write_text(
        f"import time\nopen({str(ran)!r}, 'a').write(str(time.time()) + '\\n')\nraise SystemExit(3)\n", encoding="utf-8"
    )

    result = run_stdio_server(
        tmp_path,
        module="unifi_sitemanager_mcp",
        env_prefix="SITEMANAGER",
        port=closed_port(),
        tool="sitemanager_read",
        arguments={"tool": "sitemanager_list_sites", "arguments": {}},
        wait_seconds=15,
        ready_marker="Starting FastMCP stdio server",
        settings={
            "UNIFI_SITEMANAGER_API_KEY_COMMAND": f"{sys.executable} {helper}",
            "UNIFI_DEFER_CONTROLLER_INIT": "true",
        },
    )
    said = json.dumps(tool_payload(result["call"]))
    assert "API_KEY_COMMAND" in said and "exited with status 3" in said, said
    assert [float(at) >= result["called_at"] for at in ran.read_text().split()] == [True]


@pytest.mark.parametrize("configured", [True, False])
@pytest.mark.parametrize("product", [*SERVERS, "sitemanager"])
def test_with_a_1password_token_setup_can_list_the_vault(product, configured, tmp_path):
    prefix, name = product.upper(), f"{'unifi' if product == 'network' else product}_setup_list_vault"
    login = {"UNIFI_SITEMANAGER_API_KEY": "key"} if product == "sitemanager" else {}
    unset = {} if product == "sitemanager" else {f"UNIFI_{prefix}_HOST": ""}
    result = run_stdio_server(
        tmp_path,
        module=f"unifi_{product}_mcp",
        env_prefix=prefix,
        port=closed_port(),
        tool=name,
        arguments={},
        wait_seconds=1,
        ready_marker="Starting FastMCP stdio server",
        settings={
            "UNIFI_ONEPASSWORD_TOKEN": "SENTINEL-token",
            "UNIFI_DEFER_CONTROLLER_INIT": "true",
            **(login if configured else unset),
        },
    )
    assert name in result["tools"]
    assert "not a 1Password service account token" in tool_payload(result["call"])["error"]
    assert "SENTINEL" not in json.dumps(result["call"]) + result["stderr"]
    assert (name in result["stderr"]) is not configured, "only setup mode points at it"


@pytest.mark.parametrize("product", SERVERS)
def test_setup_can_list_the_vault_with_two_consoles_too(product, tmp_path):
    prefix = product.upper()
    consoles = tmp_path / "consoles.d"
    consoles.mkdir()
    lake = consoles / "lake.env"
    lake.write_text(
        "UNIFI_HOST=192.0.2.12\nUNIFI_USERNAME=u\nUNIFI_PASSWORD=p\nUNIFI_CONSOLE_IDENTITY=mac:02:00:00:00:00:0b\n",
        encoding="utf-8",
    )
    lake.chmod(0o600)
    result = run_stdio_server(
        tmp_path,
        module=f"unifi_{product}_mcp",
        env_prefix=prefix,
        port=closed_port(),
        tool=f"{'unifi' if product == 'network' else product}_setup_list_vault",
        arguments={},
        wait_seconds=1,
        ready_marker="Starting FastMCP stdio server",
        settings={
            "UNIFI_ONEPASSWORD_TOKEN": "not-a-token",
            "UNIFI_DEFER_CONTROLLER_INIT": "true",
            f"UNIFI_{prefix}_CONSOLES_DIR": str(consoles),
            f"UNIFI_{prefix}_CONSOLE_NAME": "home",
            f"UNIFI_{prefix}_CONSOLE_IDENTITY": "mac:02:00:00:00:00:0a",
        },
    )
    assert "not a 1Password service account token" in tool_payload(result["call"]).get("error", ""), result["call"]


@pytest.mark.parametrize("runner", ["execute", "batch", "read"])
def test_no_other_tool_runs_the_vault_list(runner, tmp_path):
    name = "unifi_setup_list_vault"
    result = run_stdio_server(
        tmp_path,
        module="unifi_network_mcp",
        env_prefix="NETWORK",
        port=closed_port(),
        tool=f"unifi_{runner}",
        arguments={"operations": [{"tool": name}]} if runner == "batch" else {"tool": name},
        wait_seconds=1,
        ready_marker="Starting FastMCP stdio server",
        settings={"UNIFI_ONEPASSWORD_TOKEN": "not-a-token", "UNIFI_DEFER_CONTROLLER_INIT": "true"},
    )
    said = json.dumps(tool_payload(result["call"]))
    assert "service account token" not in said and "jobId" not in said, said
    assert name in said and "error" in said, said
