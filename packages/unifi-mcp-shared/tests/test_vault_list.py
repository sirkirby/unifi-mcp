"""The setup tool that lists what a person's vault holds."""

import importlib.util
import os

import pytest
from mcp.server.mcpserver import MCPServer
from omegaconf import OmegaConf
from unifi_core.vault import Item, ItemField, VaultRefusedError
from unifi_mcp_shared import secret_settings
from unifi_mcp_shared.vault_list import register_vault_list, vault_list_offered

CONSOLE = "op://v/console"
TOKEN = "ops_SENTINEL-token"


class FakeVault:
    scheme = "op"
    refuses = False

    async def items(self):
        if self.refuses:
            raise VaultRefusedError("1Password does not accept this service account token.")
        return [
            Item("op://v/note", "A note", "UniFi", is_login=False),
            Item("op://v/relay", "Relay", "UniFi", is_login=True),
            Item(CONSOLE, "Console", "UniFi", is_login=True),
        ]

    async def fields(self, item_id):
        assert item_id == CONSOLE
        return [
            ItemField("username", f"{CONSOLE}/username", "mcp", "username"),
            ItemField("password", f"{CONSOLE}/password", "SENTINEL-password", "password"),
            ItemField("API key", f"{CONSOLE}/abc", "SENTINEL-key", "secret"),
            ItemField("recovery", f"{CONSOLE}/def", "SENTINEL-text", "text"),
        ]


@pytest.fixture(autouse=True)
def vault(monkeypatch):
    for name in list(os.environ):
        if name.startswith("UNIFI_"):
            monkeypatch.delenv(name)
    fake = FakeVault()
    monkeypatch.setattr(secret_settings, "_onepassword", lambda token: fake)
    secret_settings.service_account.cache_clear()
    find = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name, *a: name == "onepassword" or find(name, *a))
    monkeypatch.setenv("UNIFI_ONEPASSWORD_TOKEN", TOKEN)
    return fake


@pytest.fixture
def ask():
    tools = {}

    def decorator(name, **_about):
        return lambda function: tools.setdefault(name, function)

    register_vault_list(decorator, "unifi")
    return tools["unifi_setup_list_vault"]


async def test_it_lists_items_with_logins_first(ask):
    answer = await ask()
    assert [one["name"] for one in answer["data"]["items"]] == ["Console", "Relay", "A note"]
    assert answer["data"]["items"][0] == {"id": CONSOLE, "name": "Console", "vault": "UniFi", "is_login": True}


async def test_it_shows_where_a_secret_is_and_never_the_secret(ask):
    answer = await ask(CONSOLE)
    assert answer["data"]["fields"][0] == {
        "name": "username",
        "kind": "username",
        "address": f"{CONSOLE}/username",
        "value": "mcp",
    }
    assert [one["address"] for one in answer["data"]["fields"][1:]] == [
        f"{CONSOLE}/password",
        f"{CONSOLE}/abc",
        f"{CONSOLE}/def",
    ]
    assert "SENTINEL" not in str(answer)


async def test_a_problem_is_an_answer_without_the_token(ask, vault, monkeypatch):
    vault.refuses = True
    assert await ask() == {"success": False, "error": "1Password does not accept this service account token."}

    monkeypatch.setenv("UNIFI_ONEPASSWORD_TOKEN_FILE", "/nowhere")
    answer = await ask()
    assert answer["success"] is False and "keep exactly one" in answer["error"]
    assert "SENTINEL" not in str(answer)

    monkeypatch.delenv("UNIFI_ONEPASSWORD_TOKEN")
    answer = await ask()
    assert answer["success"] is False and "UNIFI_ONEPASSWORD_TOKEN_FILE" in answer["error"]


async def test_it_says_when_support_is_not_installed(ask, monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda *_a: None)
    answer = await ask()
    assert answer["success"] is False and "not installed" in answer["error"]


@pytest.mark.parametrize(
    ("token", "http", "offered"),
    [
        ({"UNIFI_ONEPASSWORD_TOKEN": TOKEN}, False, True),
        ({"UNIFI_ONEPASSWORD_TOKEN_FILE": "/token"}, False, True),
        ({"UNIFI_ONEPASSWORD_TOKEN_COMMAND": "/bin/token"}, False, True),
        ({}, False, False),
        # Names in the vault are for the person at this computer, not for whoever reaches the port.
        ({"UNIFI_ONEPASSWORD_TOKEN": TOKEN}, True, False),
        ({"UNIFI_ONEPASSWORD_TOKEN": TOKEN}, "true", False),
    ],
)
def test_it_is_offered_only_locally_and_with_a_token(monkeypatch, token, http, offered):
    monkeypatch.delenv("UNIFI_ONEPASSWORD_TOKEN")
    for name, value in token.items():
        monkeypatch.setenv(name, value)
    assert vault_list_offered(OmegaConf.create({"http": {"enabled": http}})) is offered


async def test_clients_see_a_read_only_tool():
    server = MCPServer("test")
    register_vault_list(server.tool, "protect")
    (tool,) = await server.list_tools()
    assert tool.name == "protect_setup_list_vault"
    assert tool.annotations.read_only_hint is True
