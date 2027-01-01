"""The 1Password vault over the real SDK, with a stand-in for the SDK's native library."""

import asyncio
import json
import sys
import types

import onepassword.client
import pytest
from onepassword.errors import raise_typed_exception
from unifi_core.vault import (
    Item,
    Secret,
    VaultError,
    VaultRefusedError,
    VaultUnavailableError,
    read_secrets,
)
from unifi_core.vault.onepassword import OnePasswordVault

TOKEN = "ops_SENTINEL-token"
USER, PASSWORD = "op://home/console/username", "op://home/console/password"


class NativeError(Exception):
    def __init__(self, msg):
        super().__init__(msg)
        self.msg = msg


class NativeLibrary:
    """What the SDK calls below its Python code."""

    def __init__(self):
        self.answers = {}
        self.sign_ins = []
        self.reads = []
        self.sign_in_fails = self.read_fails = None
        self.delay = 0

    def __call__(self):
        return self

    async def init_client(self, config):
        self.sign_ins.append(config)
        await asyncio.sleep(0)
        if self.sign_in_fails:
            raise_typed_exception(NativeError(self.sign_in_fails))
        return str(len(self.sign_ins))

    async def invoke(self, config):
        call = config["invocation"]["parameters"]
        if call["name"] == "SecretsResolveAll":
            self.reads.append(call["parameters"]["secret_references"])
        await asyncio.sleep(self.delay)
        if self.read_fails:
            raise_typed_exception(NativeError(self.read_fails))
        if call["name"] != "SecretsResolveAll":
            return json.dumps(self.answers[call["name"]])
        return json.dumps({"individualResponses": {ref: self.answers[ref] for ref in self.reads[-1]}})

    def release_client(self, client_id):
        pass


def holds(secret):
    return {"content": {"secret": secret, "itemId": "i", "vaultId": "v"}, "error": None}


def values(secrets):
    return {reference: secret.value for reference, secret in secrets.items()}


def lacks(kind):
    error = {"type": kind}
    if kind == "parsing":
        error["message"] = "SENTINEL"
    return {"content": None, "error": error}


@pytest.fixture
def native(monkeypatch):
    library = NativeLibrary()
    monkeypatch.setattr(onepassword.client, "UniffiCore", library)
    return library


async def test_all_addresses_come_in_one_request(native):
    native.answers = {USER: holds("admin"), PASSWORD: holds("s3cret")}

    secrets = await read_secrets([USER, PASSWORD], [OnePasswordVault(TOKEN + "\n", version="1.2.3")])

    assert values(secrets) == {USER: "admin", PASSWORD: "s3cret"}
    assert native.reads == [[USER, PASSWORD]]
    assert [c["serviceAccountToken"] for c in native.sign_ins] == [TOKEN]
    assert native.sign_ins[0]["integrationVersion"] == "1.2.3"


async def test_one_sign_in_serves_later_and_simultaneous_reads(native):
    native.answers = {USER: holds("admin")}
    vault = OnePasswordVault(TOKEN)

    await asyncio.gather(vault.read([USER]), vault.read([USER]))
    await vault.read([USER])

    assert len(native.reads) == 3
    assert len(native.sign_ins) == 1


@pytest.mark.parametrize(
    ("given", "lasting"),
    [
        ("op://home/console/password", "op://v/i/password"),
        ("op://home/console/add more/key", "op://v/i/add more/key"),
        ("op://home/console/password?attribute=value", "op://v/i/password?attribute=value"),
        ("op://v/i/password", "op://v/i/password"),
    ],
)
async def test_the_address_to_save_survives_a_new_name_for_the_vault_or_the_item(native, given, lasting):
    native.answers = {given: holds("s3cret")}
    assert await OnePasswordVault(TOKEN).read([given]) == {given: Secret("s3cret", lasting)}


async def test_a_changed_secret_is_seen_by_the_next_read(native):
    vault = OnePasswordVault(TOKEN)
    native.answers = {PASSWORD: holds("before")}
    assert values(await vault.read([PASSWORD])) == {PASSWORD: "before"}
    native.answers = {PASSWORD: holds("after")}
    assert values(await vault.read([PASSWORD])) == {PASSWORD: "after"}


@pytest.mark.parametrize(
    ("kind", "words"),
    [
        ("parsing", "op://vault/item/field"),
        ("vaultNotFound", "no such vault"),
        ("itemNotFound", "no such item"),
        ("noMatchingSections", "no such section"),
        ("fieldNotFound", "no such field"),
        ("tooManyVaults", "the vault's ID"),
        ("tooManyItems", "the item's ID"),
        ("tooManyMatchingFields", "the field's ID"),
        ("unableToParsePrivateKey", "could not read this address"),
    ],
)
async def test_a_wrong_address_says_what_is_wrong_and_keeps_the_sign_in(native, kind, words):
    native.answers = {USER: holds("admin"), PASSWORD: lacks(kind)}
    vault = OnePasswordVault(TOKEN)

    with pytest.raises(VaultRefusedError) as refused:
        await vault.read([USER, PASSWORD])

    assert words in str(refused.value)
    assert refused.value.reference == PASSWORD
    assert "SENTINEL" not in str(refused.value)
    assert values(await vault.read([USER])) == {USER: "admin"}
    assert len(native.sign_ins) == 1


VAULT_ID, ITEM_ID = "v" * 26, "i" * 26
ITEM = f"op://{VAULT_ID}/{ITEM_ID}"
DAY = "2026-01-01T00:00:00Z"


def item(title, category="Login", state="active", item_id=ITEM_ID):
    kept = {"id": item_id, "title": title, "category": category, "vaultId": VAULT_ID, "state": state}
    return {**kept, "websites": [], "tags": [], "createdAt": DAY, "updatedAt": DAY}


def field(field_id, title, kind, value="SENTINEL", section=None):
    return {"id": field_id, "title": title, "fieldType": kind, "value": value, "sectionId": section}


async def test_everything_the_token_may_read_can_be_listed(native, monkeypatch):
    import onepassword.vaults

    # What the SDK makes of a vault is its own matter: only the ID and title count here.
    async def vaults(_self):
        return [types.SimpleNamespace(id=VAULT_ID, title="Consoles")]

    monkeypatch.setattr(onepassword.vaults.Vaults, "list", vaults)
    native.answers["ItemsList"] = [
        item("Gateway"),
        item("Key", "ApiCredentials", item_id="k" * 26),
        item("Old", state="archived", item_id="o" * 26),
    ]
    assert await OnePasswordVault(TOKEN).items() == [
        Item(ITEM, "Gateway", "Consoles", True),
        Item(f"op://{VAULT_ID}/{'k' * 26}", "Key", "Consoles", False),
    ]


def holding(*fields):
    about = {"id": ITEM_ID, "title": "Gateway", "category": "Login", "vaultId": VAULT_ID, "sections": [], "notes": ""}
    rest = {"tags": [], "websites": [], "version": 1, "files": [], "createdAt": DAY, "updatedAt": DAY}
    return {**about, **rest, "fields": list(fields)}


async def test_an_items_fields_come_with_addresses_that_stay(native):
    native.answers["ItemsGet"] = holding(
        field("username", "Benutzername", "Text", "bot"),
        field("password", "Passwort", "Concealed"),
        field("abc123", "What I use in Protect", "Concealed", section="add more"),
        field("def456", "Not hidden", "Text"),
        field("ghi789", "Empty", "Concealed", ""),
        field("TOTP_1", "one-time password", "Totp"),
        field("a/b", "Cannot stand in an address", "Concealed"),
    )
    found = await OnePasswordVault(TOKEN).fields(ITEM)
    assert [(one.kind, one.address.removeprefix(ITEM)) for one in found] == [
        ("username", "/username"),
        ("password", "/password"),
        ("secret", "/add more/abc123"),
        ("text", "/def456"),
    ]
    assert found[0].value == "bot" and "SENTINEL" not in repr(found) and ITEM not in repr(found)


@pytest.mark.parametrize(
    ("found", "kind"),
    [
        (field("password", "username", "Concealed"), "password"),
        (field("password", "username", "Text"), "password"),
        (field("username", "username", "Concealed"), "secret"),
        (field("abc123", " Username ", "Concealed", section="add more"), "secret"),
        (field("TOTP_1", "username", "Totp"), None),
        (field("abc123", "username", "SshKey"), None),
        (field("abc123", "Username", "Email"), "username"),
    ],
)
async def test_what_1password_hides_is_never_called_a_username(native, found, kind):
    native.answers["ItemsGet"] = holding(found)
    assert [one.kind for one in await OnePasswordVault(TOKEN).fields(ITEM)] == ([kind] if kind else [])


@pytest.mark.parametrize("other", ["", "SENTINEL", f"{ITEM}/password", f"op://{VAULT_ID}/../{ITEM_ID}"])
async def test_what_is_not_an_item_is_never_asked_for(native, other):
    with pytest.raises(VaultRefusedError, match="not an item"):
        await OnePasswordVault(TOKEN).fields(other)
    assert not native.sign_ins


async def test_a_list_that_fails_is_explained_like_a_read(native):
    native.read_fails = "authentication error: you are not authenticated SENTINEL"
    with pytest.raises(VaultRefusedError, match="revoked or expired") as refused:
        await OnePasswordVault(TOKEN).items()
    assert "SENTINEL" not in str(refused.value)


@pytest.mark.parametrize("token", ["", "SENTINEL", "Bearer ops_SENTINEL"])
async def test_what_is_not_a_token_is_never_sent(native, token):
    with pytest.raises(VaultRefusedError, match="starts with ops_") as refused:
        await OnePasswordVault(token).read([USER])
    assert "SENTINEL" not in str(refused.value)
    assert native.sign_ins == []


async def test_a_token_the_real_library_refuses(monkeypatch):
    """No stand-in: the native library checks a token's form before it connects."""
    with pytest.raises(VaultRefusedError, match="does not accept this service account token"):
        await OnePasswordVault("ops_not-a-real-token").read([USER])


@pytest.mark.parametrize("where", ["sign_in_fails", "read_fails"])
async def test_a_token_1password_turns_down_needs_someone_to_fix_it(native, where):
    setattr(native, where, "authentication error: you are not authenticated SENTINEL")
    with pytest.raises(VaultRefusedError, match="revoked or expired") as refused:
        await OnePasswordVault(TOKEN).read([USER])
    assert "SENTINEL" not in str(refused.value)


LIMIT = json.dumps({"name": "RateLimitExceeded", "message": "SENTINEL"})
EXPIRED = json.dumps({"name": "AuthExpired", "message": "SENTINEL"})
OFFLINE = "authentication error: request library: error sending request for url SENTINEL"


@pytest.mark.parametrize("where", ["sign_in_fails", "read_fails"])
@pytest.mark.parametrize(
    ("said", "words"), [(LIMIT, "request limit"), (EXPIRED, "sign-in ended"), (OFFLINE, "could not be read")]
)
async def test_a_failure_can_be_tried_again(native, where, said, words):
    native.answers = {USER: holds("admin")}
    vault = OnePasswordVault(TOKEN)
    setattr(native, where, said)

    with pytest.raises(VaultUnavailableError, match=words) as failed:
        await vault.read([USER])
    assert "SENTINEL" not in str(failed.value)
    assert failed.value.__cause__ is None and failed.value.__suppress_context__

    setattr(native, where, None)
    assert values(await vault.read([USER])) == {USER: "admin"}


@pytest.mark.parametrize(
    ("said", "sign_ins"), [(LIMIT, 1), (OFFLINE, 1), (EXPIRED, 4), ("you are not authenticated", 4)]
)
async def test_only_a_sign_in_that_ended_is_made_again(native, said, sign_ins):
    """The SDK never frees a client, so an outage must not cost one for every try."""
    native.answers, native.read_fails = {USER: holds("admin")}, said
    vault = OnePasswordVault(TOKEN)

    for _ in range(3):
        with pytest.raises(VaultError):
            await vault.read([USER])
    native.read_fails = None

    assert values(await vault.read([USER])) == {USER: "admin"}
    assert len(native.sign_ins) == sign_ins


async def test_no_answer_ends_in_time(native):
    native.answers, native.delay = {USER: holds("admin")}, 30
    vault = OnePasswordVault(TOKEN, read_seconds=0.02)
    with pytest.raises(VaultUnavailableError, match="in time"):
        await vault.read([USER])

    native.delay = 0
    assert values(await vault.read([USER])) == {USER: "admin"}
    assert len(native.sign_ins) == 1


async def test_a_cancelled_read_stays_cancelled(native):
    native.answers, native.delay = {USER: holds("admin")}, 30
    reading = asyncio.create_task(OnePasswordVault(TOKEN).read([USER]))
    await asyncio.sleep(0.01)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading


async def test_without_the_extra_the_message_says_what_to_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "onepassword.client", None)
    with pytest.raises(VaultRefusedError, match=r"unifi-core\[onepassword\]"):
        await OnePasswordVault(TOKEN).read([USER])


@pytest.mark.parametrize("error", [ImportError("SENTINEL"), OSError("SENTINEL")])
async def test_where_the_native_library_does_not_load_a_retry_is_not_suggested(monkeypatch, error):
    def load():
        raise error

    monkeypatch.setattr(onepassword.client, "UniffiCore", load)
    with pytest.raises(VaultRefusedError, match="does not run on this system") as refused:
        await OnePasswordVault(TOKEN).read([USER])
    assert "SENTINEL" not in str(refused.value)


def test_the_token_does_not_show():
    assert "SENTINEL" not in repr(OnePasswordVault(TOKEN))
