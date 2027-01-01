"""Reading secrets through any vault, shown with one that needs no sign-in."""

import pytest
from unifi_core.exceptions import UniFiError
from unifi_core.vault import Secret, VaultError, VaultRefusedError, VaultUnavailableError, read_secrets, scheme_of


class FakeVault:
    def __init__(self, scheme, secrets):
        self.scheme = scheme
        self.secrets = secrets
        self.reads = []

    async def read(self, references):
        self.reads.append(references)
        return {
            reference: Secret(self.secrets[reference], f"{reference}#id")
            for reference in references
            if reference in self.secrets
        }


async def values(references, vaults):
    return {reference: secret.value for reference, secret in (await read_secrets(references, vaults)).items()}


async def test_each_vault_is_read_once_for_all_its_addresses():
    one = FakeVault("one", {"one://a": "first", "one://b": "second"})
    two = FakeVault("two", {"two://c": "third"})
    idle = FakeVault("idle", {})

    secrets = await values(["one://a", "two://c", "one://b", "one://a"], [one, two, idle])

    assert secrets == {"one://a": "first", "one://b": "second", "two://c": "third"}
    assert one.reads == [["one://a", "one://b"]]
    assert two.reads == [["two://c"]]
    assert idle.reads == []


async def test_nothing_to_read_reads_nothing():
    vault = FakeVault("one", {})
    assert await read_secrets([], [vault]) == {}
    assert vault.reads == []


@pytest.mark.parametrize("pasted", ["hunter2-SENTINEL", "other://SENTINEL", "one://", "://SENTINEL", ""])
async def test_what_is_not_an_address_here_is_refused_before_any_read_and_not_repeated(pasted):
    vault = FakeVault("one", {"one://a": "first"})

    with pytest.raises(VaultRefusedError) as refused:
        await read_secrets(["one://a", pasted], [vault])

    assert vault.reads == []
    assert "SENTINEL" not in str(refused.value)
    assert "one://" in str(refused.value)
    assert refused.value.reference == pasted


async def test_without_a_vault_the_message_says_so():
    with pytest.raises(VaultRefusedError, match="no vault is set up"):
        await read_secrets(["one://a"], [])


@pytest.mark.parametrize("stored", ["secret\n", "secret\r\n", "secret"])
async def test_a_trailing_newline_is_not_part_of_the_secret(stored):
    assert await values(["one://a"], [FakeVault("one", {"one://a": stored})]) == {"one://a": "secret"}


async def test_the_lasting_address_comes_along_and_neither_shows_in_a_log():
    secret = (await read_secrets(["one://a"], [FakeVault("one", {"one://a": "SENTINEL\n"})]))["one://a"]
    assert secret == Secret("SENTINEL", "one://a#id")
    assert "SENTINEL" not in repr(secret) and "one://" not in repr(secret)


async def test_spaces_are_part_of_the_secret():
    assert await values(["one://a"], [FakeVault("one", {"one://a": " se cret "})]) == {"one://a": " se cret "}


@pytest.mark.parametrize(
    ("stored", "error", "words"),
    [
        ("", VaultRefusedError, "empty value"),
        ("\n", VaultRefusedError, "empty value"),
        ("SENTINEL\nsecond", VaultRefusedError, "more than one line"),
        ("SENTINEL\rsecond", VaultRefusedError, "more than one line"),
        (None, VaultUnavailableError, "left this secret out"),
    ],
)
async def test_a_value_that_cannot_be_a_password_is_refused(stored, error, words):
    vault = FakeVault("one", {} if stored is None else {"one://a": stored})
    with pytest.raises(error, match=words) as refused:
        await read_secrets(["one://a"], [vault])
    assert "SENTINEL" not in str(refused.value)
    assert refused.value.reference == "one://a"


def test_errors_are_ordinary_exceptions():
    """A connection attempt survives an Exception; anything wider would end the server."""
    assert issubclass(VaultError, UniFiError)
    assert issubclass(VaultError, Exception)


@pytest.mark.parametrize(
    ("reference", "scheme"), [("op://v/i/f", "op"), ("op://", ""), ("op:/v", ""), ("plain", ""), ("", "")]
)
def test_scheme_of(reference, scheme):
    assert scheme_of(reference) == scheme
