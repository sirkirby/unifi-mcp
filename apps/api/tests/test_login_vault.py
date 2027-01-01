"""Logins that stay in 1Password: storing their addresses, reading them to connect, and choosing them in the page."""

import asyncio
import json
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from cryptography.exceptions import InvalidTag
from fake_controller import FAKE_PASSWORD, FAKE_USERNAME, FakeController, closed_port
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from uiprotect.exceptions import NotAuthorized
from unifi_api.auth.api_key import generate_key, hash_key
from unifi_api.db.models import ApiKey, Controller, SiteManagerConnection
from unifi_api.services.controllers import update_controller
from unifi_api.services.login_vault import TOKEN, LoginVault
from unifi_api.services.managers import ControllerInitializationFailed
from unifi_api.services.sitemanager_connections import associated_data, stored_key
from unifi_core.access.managers.connection_manager import AccessConnectionManager
from unifi_core.exceptions import UniFiAuthError
from unifi_core.vault import Item, ItemField, Secret, VaultRefusedError, VaultUnavailableError

from tests.test_admin_controllers import _bootstrap_app_with_admin_key

PASSWORD, TOKEN_AT = "op://Home/Console/password", "op://Home/Keys/key"
LASTING = {PASSWORD: "op://v1/i1/password", TOKEN_AT: "op://v1/i2/key"}


class FakeVault:
    """Holds a password and a key, each at an address by name and one by ID, and counts how often it is read."""

    scheme = "op"

    def __init__(self):
        self.values = {PASSWORD: FAKE_PASSWORD, TOKEN_AT: "the-key"}
        self.reads = 0
        self.down = False

    def _answers(self):
        if self.down:
            raise VaultUnavailableError("1Password did not answer in time.")

    async def read(self, references):
        self.reads += 1
        self._answers()
        names = {lasting: name for name, lasting in LASTING.items()}
        found = {}
        for reference in references:
            name = names.get(reference, reference)
            if name not in self.values:
                raise VaultRefusedError("1Password found no such item in that vault.", reference=reference)
            found[reference] = Secret(self.values[name], LASTING[name])
        return found

    async def items(self):
        self._answers()
        return [Item("op://v1/i2", "Keys", "Home", False), Item("op://v1/i1", "Console", "Home", True)]

    async def fields(self, item_id):
        self._answers()
        if item_id == "op://v1/i1":
            return [
                ItemField("username", "op://v1/i1/username", FAKE_USERNAME, "username"),
                ItemField("password", LASTING[PASSWORD], self.values[PASSWORD], "password"),
            ]
        return [
            ItemField("key", LASTING[TOKEN_AT], self.values[TOKEN_AT], "secret"),
            ItemField("note", "op://v1/i2/note", "a note", "text"),
        ]


class Api:
    def __init__(self, app, client, vault):
        self.app, self.client, self.vault = app, client, vault

    async def add(self, **fields):
        fields = {"name": "home", "base_url": "https://127.0.0.1:1", "product_kinds": ["network"]} | fields
        return await self.client.post("/v1/controllers", json={"username": FAKE_USERNAME, "verify_tls": False} | fields)

    async def stored(self):
        async with self.app.state.sessionmaker() as session:
            row = (await session.scalars(select(Controller))).one()
        return json.loads(self.app.state.cipher.decrypt(row.credentials_blob))


@pytest_asyncio.fixture
async def api(tmp_path, monkeypatch):
    monkeypatch.setenv("UNIFI_API_DB_KEY", "k")
    monkeypatch.setenv(TOKEN, "ops_made-up")
    app, key = await _bootstrap_app_with_admin_key(tmp_path)
    vault = app.state.login_vault._vault = FakeVault()
    headers = {"Authorization": f"Bearer {key}"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=headers) as client:
        yield Api(app, client, vault)
    await app.state.engine.dispose()


@pytest_asyncio.fixture(params=["network", "protect", "access"])
async def console(request, tmp_path):
    fake = FakeController(request.param)
    fake.password = FAKE_PASSWORD
    fake.port = closed_port()
    await fake.start(fake.port, tmp_path)
    yield fake
    await fake.close()


# -- what is stored ---------------------------------------------------------------


async def test_the_address_is_stored_by_id_and_the_secret_is_not(api):
    answer = await api.add(password_ref=PASSWORD, api_token_ref=TOKEN_AT)
    assert answer.status_code == 201, answer.text
    assert await api.stored() == {
        "username": FAKE_USERNAME,
        "password": "",
        "api_token": None,
        "password_ref": LASTING[PASSWORD],
        "api_token_ref": LASTING[TOKEN_AT],
    }
    assert api.vault.reads == 1


@pytest.mark.parametrize(
    "given, status, said",
    [
        ({"password_ref": "op://Home/Nothing/password"}, 422, "The password could not be read from 1Password."),
        ({"password_ref": "hunter2"}, 422, "not an address"),
        ({"password": "typed", "password_ref": PASSWORD}, 422, "either password or password_ref"),
        ({"password_ref": PASSWORD, "product_kinds": ["drive"], "username": ""}, 422, "username"),
    ],
)
async def test_an_address_that_cannot_work_is_refused_when_it_is_given(api, given, status, said):
    answer = await api.add(**given)
    assert answer.status_code == status and said in answer.text
    async with api.app.state.sessionmaker() as session:
        assert (await session.scalars(select(Controller))).all() == []


async def use_a_write_key(api):
    async with api.app.state.sessionmaker() as session:
        key = generate_key()
        session.add(
            ApiKey(
                id="w",
                prefix=key.prefix,
                hash=hash_key(key.plaintext),
                scopes="read,write",
                name="w",
                created_at=datetime.now(timezone.utc),
            )
        )
        await session.commit()
    api.client.headers["Authorization"] = f"Bearer {key.plaintext}"


async def test_only_an_admin_gives_an_address(api):
    cid = (await api.add(password="typed")).json()["id"]
    await use_a_write_key(api)
    for given in ({"password_ref": PASSWORD}, {"password": "typed", "api_token_ref": TOKEN_AT}):
        assert (await api.add(name="other", **given)).status_code == 403
        assert (await api.client.patch(f"/v1/controllers/{cid}", json=given)).status_code == 403
    assert api.vault.reads == 0 and (await api.stored())["password"] == "typed"
    assert (await api.client.patch(f"/v1/controllers/{cid}", json={"password": "new"})).status_code == 200


@pytest.mark.parametrize("login", [{"password": "typed"}, {"password_ref": PASSWORD}])
async def test_only_an_admin_sends_a_stored_login_somewhere_else(api, login):
    pin = "ab" * 32
    cid = (await api.add(**login, verify_tls=True, tls_fingerprint=pin)).json()["id"]
    url = f"/v1/controllers/{cid}"
    elsewhere = [
        {"base_url": "https://192.0.2.1"},
        {"verify_tls": False},
        {"tls_fingerprint": ""},
        {"tls_fingerprint": "cd" * 32},
        {"reset_identity": True},
    ]
    same = {"name": "renamed", "base_url": "https://127.0.0.1:1", "verify_tls": True, "tls_fingerprint": pin}
    admin = api.client.headers["Authorization"]
    await use_a_write_key(api)
    for change in elsewhere:
        assert (await api.client.patch(url, json=change)).status_code == 403, change
    assert (await api.client.patch(url, json=same)).status_code == 200
    api.client.headers["Authorization"] = admin
    for change in elsewhere:
        assert (await api.client.patch(url, json=change)).status_code == 200, change


async def test_a_write_key_cannot_undo_an_admins_move_that_it_overtakes(api):
    cid = (await api.add(password="typed")).json()["id"]
    await use_a_write_key(api)
    async with api.app.state.sessionmaker() as session:
        await update_controller(session, api.app.state.cipher, cid, base_url="https://192.0.2.1")
        # Names the address that is stored until the admin's change is committed.
        change = api.client.patch(f"/v1/controllers/{cid}", json={"base_url": "https://127.0.0.1:1"})
        overtaking = asyncio.create_task(change)
        await asyncio.sleep(0.3)
        await session.commit()
    assert (await overtaking).status_code == 403
    assert (await api.client.get(f"/v1/controllers/{cid}")).json()["base_url"] == "https://192.0.2.1"


async def test_a_refusal_never_quotes_the_address(api):
    answer = await api.add(password_ref="op://Home/hunter2/password")
    assert "hunter2" not in answer.text


async def test_a_vault_that_does_not_answer_saves_nothing(api):
    api.vault.down = True
    answer = await api.add(password_ref=PASSWORD)
    assert answer.status_code == 503 and "did not answer" in answer.text


async def test_without_a_token_the_setting_is_named(api):
    api.app.state.login_vault = LoginVault()
    answer = await api.add(password_ref=PASSWORD)
    assert answer.status_code == 422 and TOKEN in answer.text


async def test_an_address_and_a_value_replace_each_other(api):
    cid = (await api.add(password="typed", api_token="typed-key")).json()["id"]

    async def change(**fields):
        answer = await api.client.patch(f"/v1/controllers/{cid}", json=fields)
        assert answer.status_code == 200, answer.text
        return await api.stored()

    stored = await change(name="renamed", password_ref=PASSWORD)
    assert stored["password"] == "" and stored["password_ref"] == LASTING[PASSWORD]
    assert stored["api_token"] == "typed-key" and "api_token_ref" not in stored
    assert (await api.client.get(f"/v1/controllers/{cid}")).json()["name"] == "renamed"
    stored = await change(api_token_ref=TOKEN_AT)
    assert not stored["api_token"] and stored["api_token_ref"] == LASTING[TOKEN_AT]
    stored = await change(password="typed-again", api_token_ref="")
    assert stored["password"] == "typed-again" and "password_ref" not in stored
    assert not stored["api_token"] and "api_token_ref" not in stored


async def test_the_last_password_cannot_be_taken_away(api):
    cid = (await api.add(password_ref=PASSWORD)).json()["id"]
    answer = await api.client.patch(f"/v1/controllers/{cid}", json={"password_ref": ""})
    assert answer.status_code == 422 and (await api.stored())["password_ref"] == LASTING[PASSWORD]


# -- connecting -------------------------------------------------------------------


async def connect(api, console):
    async with api.app.state.sessionmaker() as session:
        cid = (await session.scalars(select(Controller))).one().id
        return await api.app.state.manager_factory.get_connection_manager(session, cid, console.product)


async def added(api, console):
    answer = await api.add(
        base_url=f"https://127.0.0.1:{console.port}", product_kinds=[console.product], password_ref=PASSWORD
    )
    assert answer.status_code == 201, answer.text
    return answer.json()["id"]


async def test_it_connects_with_what_the_vault_holds_now(api, console):
    await added(api, console)
    api.vault.values[PASSWORD] = console.password = "changed-since"
    await connect(api, console)
    await connect(api, console)
    assert console.logins == 1 and api.vault.reads == 2  # Once to save, once to connect.


async def test_nothing_is_sent_while_it_cannot_be_read_and_a_probe_tries_at_once(api, console):
    cid = await added(api, console)
    api.vault.down = True
    for _ in range(3):
        with pytest.raises(ConnectionError, match="password could not be read from 1Password"):
            await connect(api, console)
    assert console.logins == 0 and api.vault.reads == 2  # Later calls wait instead of asking again.

    probe = (await api.client.post(f"/v1/controllers/{cid}/probe")).json()
    assert not probe["ok"] and "1Password" in json.dumps(probe) and api.vault.reads == 3
    api.vault.down = False
    with pytest.raises(ConnectionError):
        await connect(api, console)
    assert (await api.client.post(f"/v1/controllers/{cid}/probe")).json()["ok"]
    await connect(api, console)


READS = {
    "network": ("/v1/sites/default/networks", "unifi_list_networks"),
    "protect": ("/v1/sites/default/cameras", "protect_list_cameras"),
    "access": ("/v1/sites/default/doors", "access_list_doors"),
    "innerspace": ("/v1/sites/default/innerspace/floor-plans", "innerspace_list_floor_plans"),
    "drive": ("/v1/sites/default/drive/storage-pools", "drive_list_storage_pools"),
}


@pytest.mark.parametrize("product", READS)
async def test_a_caller_is_told_that_the_login_could_not_be_read(api, product):
    path, tool = READS[product]
    cid = (await api.add(product_kinds=[product], password_ref=PASSWORD)).json()["id"]
    api.vault.down = True
    for answer in (
        await api.client.get(f"{path}?controller={cid}"),
        await api.client.post(f"/v1/actions/{tool}", json={"site": "default", "controller": cid, "args": {}}),
    ):
        assert answer.status_code == 503, answer.text
        assert answer.json()["detail"]["kind"] == "login_not_read"
        assert "The password could not be read from 1Password" in answer.json()["detail"]["message"]


async def test_graphql_says_that_the_login_could_not_be_read(api):
    cid = (await api.add(password_ref=PASSWORD)).json()["id"]
    api.vault.down = True
    query = f'{{network{{networks(controller:"{cid}"){{items{{name}}}}}}}}'
    error = (await api.client.post("/v1/graphql", json={"query": query})).json()["errors"][0]
    assert error["extensions"]["code"] == "LOGIN_NOT_READ" and "1Password" in error["message"]


async def test_one_read_serves_every_product(api):
    answer = await api.add(product_kinds=["innerspace", "drive"], password_ref=PASSWORD)
    probe = (await api.client.post(f"/v1/controllers/{answer.json()['id']}/probe")).json()
    assert not probe["ok"] and api.vault.reads == 2, probe


async def test_a_vault_that_fails_after_a_connection_worked_gives_the_same_answer(api, console):
    cid = await added(api, console)
    path, tool = READS[console.product]
    assert (await api.client.get(f"{path}?controller={cid}")).status_code == 200
    _, login = api.app.state.manager_factory._vault_logins[cid]
    api.vault.down = True
    assert (await api.client.get(f"{path}?controller={cid}")).status_code == 200  # Nothing needs to be read.

    login.secrets.refused("password")
    for answer in (
        await api.client.get(f"{path}?controller={cid}"),
        await api.client.post(f"/v1/actions/{tool}", json={"site": "default", "controller": cid, "args": {}}),
    ):
        assert answer.status_code == 503 and answer.json()["detail"]["kind"] == "login_not_read", answer.text


async def test_once_the_console_refused_the_login_a_failing_vault_is_named(api, tmp_path):
    fake = FakeController("protect")
    fake.password, fake.port = FAKE_PASSWORD, closed_port()
    await fake.start(fake.port, tmp_path)
    cid = await added(api, fake)
    path = f"/v1/sites/default/events?controller={cid}"
    assert (await api.client.get(path)).status_code == 200
    fake.password = "changed-since"
    fake._issued_tokens.clear()
    api.vault.down = True
    with pytest.raises(NotAuthorized):  # This one the console refused; the vault was not asked yet.
        await api.client.get(path)
    for _ in range(2):
        answer = await api.client.get(path)
        print(answer.status_code, answer.text[:300])
        assert answer.status_code == 503 and answer.json()["detail"]["kind"] == "login_not_read"
    await fake.close()


async def test_the_vault_is_read_before_the_console_is_asked_which_one_it_is(api, console):
    await api.add(name="another", password="typed")
    cid = await added(api, console)
    api.vault.down = True
    answer = await api.client.get(f"{READS[console.product][0]}?controller={cid}")
    assert answer.status_code == 503 and answer.json()["detail"]["kind"] == "login_not_read", answer.text
    assert console.seen == []


async def test_a_probe_frees_connections_that_wait_for_the_vault(api, console):
    cid = await added(api, console)
    factory = api.app.state.manager_factory
    await connect(api, console)
    cached = list(factory._connection_cache.values())
    assert (await api.client.post(f"/v1/controllers/{cid}/probe")).json()["ok"]
    assert list(factory._connection_cache.values()) == cached  # Healthy, so left alone.

    factory._vault_logins[cid][1].secrets.refused("password")
    api.vault.down = True
    with pytest.raises(ConnectionError, match="1Password"):
        await connect(api, console)
    api.vault.down = False
    assert (await api.client.post(f"/v1/controllers/{cid}/probe")).json()["ok"]
    await connect(api, console)
    assert list(factory._connection_cache.values()) != cached


# -- a token for each product -------------------------------------------------------


@pytest.mark.parametrize(
    "tokens, protect, access",
    [
        ({"api_token": "general"}, "general", "general"),
        ({"api_token": "general", "access_api_token": "own"}, "general", "own"),
        ({"access_api_token": "own"}, None, "own"),
        ({"api_token": "general", "access_api_token_ref": TOKEN_AT}, "general", "the-key"),
        ({"api_token_ref": TOKEN_AT, "access_api_token": "own"}, "the-key", "own"),
        ({"api_token_ref": TOKEN_AT}, "the-key", "the-key"),
    ],
)
async def test_access_uses_its_own_token_when_there_is_one(api, tmp_path, monkeypatch, tokens, protect, access):
    factory = api.app.state.manager_factory

    async def as_built(cm, product, **_):
        return cm

    monkeypatch.setattr(factory, "_require_initialized", as_built)
    answer = await api.add(product_kinds=["protect", "access"], password_ref=PASSWORD, **tokens)
    assert answer.status_code == 201, answer.text
    used = {}
    async with api.app.state.sessionmaker() as session:
        for product in ("protect", "access"):
            cm = await factory.get_connection_manager(session, answer.json()["id"], product)
            await cm._late.settle("password", "api_key")
            used[product] = cm._late.get("api_key", cm._api_key)
            assert cm._late.get("password") == FAKE_PASSWORD
    assert used == {"protect": protect, "access": access}
    assert api.vault.reads == 2  # Once to save, once for both connections.


async def test_a_refused_access_token_is_read_again_and_no_other_secret(api):
    login = api.app.state.login_vault.login({"password": LASTING[PASSWORD], "access_api_token": LASTING[TOKEN_AT]})
    access, protect = login.for_connection("access_api_token"), login.for_connection("api_token")
    await access.settle("api_key")
    assert "api_key" in access and "api_key" not in protect and protect.get("api_key", "typed") == "typed"
    api.vault.values[TOKEN_AT] = "replaced"
    protect.refused("api_key")
    await access.settle("api_key")
    assert access.get("api_key") == "the-key"
    access.refused("api_key")
    await access.settle("api_key")
    assert access.get("api_key") == "replaced"


async def test_an_access_token_alone_serves_access_only(api):
    alone = {"username": "", "access_api_token": "own"}
    assert (await api.add(**alone, product_kinds=["access"])).status_code == 201
    assert (await api.add(**alone, product_kinds=["network"])).status_code == 422
    assert (await api.add(**alone, product_kinds=["access", "network"])).status_code == 422


async def test_an_access_token_is_changed_and_removed(api):
    cid = (await api.add(password="typed", access_api_token_ref=TOKEN_AT)).json()["id"]
    url = f"/v1/controllers/{cid}"
    assert (await api.stored())["access_api_token_ref"] == LASTING[TOKEN_AT]
    assert (await api.client.patch(url, json={"access_api_token": "own"})).status_code == 200
    stored = await api.stored()
    assert stored["access_api_token"] == "own" and "access_api_token_ref" not in stored
    assert (await api.client.patch(url, json={"access_api_token": ""})).status_code == 200
    assert not (await api.stored())["access_api_token"]


async def test_visitors_say_that_access_needs_a_token(api, tmp_path):
    fake = FakeController("access")
    fake.password, fake.port = FAKE_PASSWORD, closed_port()
    await fake.start(fake.port, tmp_path)
    url = f"https://127.0.0.1:{fake.port}"
    cid = (await api.add(product_kinds=["access"], base_url=url, password=FAKE_PASSWORD)).json()["id"]
    for path in ("visitors", "visitors/0000"):
        answer = await api.client.get(f"/v1/sites/default/{path}?controller={cid}")
        assert answer.status_code == 501 and answer.json()["detail"]["kind"] == "api_key_required", answer.text
    action = {"site": "default", "controller": cid, "args": {}}
    answer = (await api.client.post("/v1/actions/access_list_visitors", json=action)).json()
    assert "access_api_token" in answer["error"], answer
    await fake.close()


async def test_visitors_say_so_when_the_only_credential_is_a_refused_token(api, monkeypatch):
    alone = {"username": "", "access_api_token": "wrong", "product_kinds": ["access"]}
    cid = (await api.add(**alone)).json()["id"]
    url, action = f"/v1/sites/default/visitors?controller={cid}", {"site": "default", "controller": cid, "args": {}}

    async def both():
        rest = await api.client.get(url)
        return rest, (await api.client.post("/v1/actions/access_list_visitors", json=action)).json()["error"]

    async def refused(cm):
        cm._path_failures.append(UniFiAuthError("no"))

    with monkeypatch.context() as patched:
        patched.setattr(AccessConnectionManager, "_try_api_client", refused)
        rest, said = await both()
        assert rest.status_code == 501 and rest.json()["detail"]["kind"] == "api_key_required", rest.text
        assert "access_api_token" in said

    with pytest.raises(ControllerInitializationFailed):  # An unreachable console is no token problem.
        await api.client.get(url)


# -- choosing in the admin page ---------------------------------------------------


async def test_the_page_lists_names_and_never_a_password_or_key(api):
    items = (await api.client.get("/admin/vault/_items?purpose=password_ref")).text
    assert items.index("Console") < items.index("Keys")  # Logins first.
    fields = (await api.client.get("/admin/vault/_fields?purpose=password_ref&item=op://v1/i1")).text
    assert f'value="{FAKE_USERNAME}"' in fields and f'value="{LASTING[PASSWORD]}" selected' in fields
    keys = (await api.client.get("/admin/vault/_fields?purpose=api_token_ref&item=op://v1/i2")).text
    assert f'value="{LASTING[TOKEN_AT]}" selected' in keys and "note" in keys
    for shown in (items, fields, keys):
        assert FAKE_PASSWORD not in shown and "the-key" not in shown and "a note" not in shown


async def test_the_page_says_why_it_cannot_list(api):
    api.vault.down = True
    for path in ("_items?purpose=password_ref", "_fields?purpose=password_ref&item=op://v1/i1"):
        answer = await api.client.get(f"/admin/vault/{path}")
        assert answer.status_code == 200 and "did not answer" in answer.text


async def test_only_an_administrator_sees_the_vault(api):
    answer = await api.client.get("/admin/vault/_items?purpose=password_ref", headers={"Authorization": "Bearer no"})
    assert answer.status_code == 401


async def test_the_form_offers_the_vault_only_when_signed_in(api):
    form = (await api.client.get("/admin/controllers/_new_form")).text
    assert form.count("Choose from 1Password") == 3 and TOKEN not in form
    api.app.state.login_vault = LoginVault()
    form = (await api.client.get("/admin/controllers/_new_form")).text
    assert "Choose from 1Password" not in form and TOKEN in form


async def test_what_was_chosen_is_saved_and_kept_by_a_blank_form(api):
    form = {"name": "home", "base_url": "https://127.0.0.1:1", "product_kinds": ["network"], "vault_item": "op://v1/i1"}
    chosen = form | {"username": FAKE_USERNAME, "password_ref": LASTING[PASSWORD]}
    assert (await api.client.post("/admin/controllers/create", data=chosen)).status_code == 200
    before = await api.stored()
    assert before["password_ref"] == LASTING[PASSWORD]
    cid = (await api.client.get("/v1/controllers")).json()[0]["id"]
    assert "(in 1Password)" in (await api.client.get(f"/admin/controllers/{cid}/_edit_form")).text
    assert (await api.client.post(f"/admin/controllers/{cid}/update", data=form)).status_code == 200
    assert await api.stored() == before


# -- the cloud key ----------------------------------------------------------------


async def test_the_cloud_key_can_stay_in_the_vault(api):
    where = "/v1/sitemanager/connection"
    answer = await api.client.post(where, json={"name": "cloud", "site_manager_api_key_ref": TOKEN_AT})
    assert answer.status_code == 201, answer.text
    async with api.app.state.sessionmaker() as session:
        row = (await session.scalars(select(SiteManagerConnection))).one()
    cipher = api.app.state.cipher
    assert stored_key(cipher, row) == ("", LASTING[TOKEN_AT])
    with pytest.raises(InvalidTag):  # An older server finds no key, instead of sending the address as one.
        cipher.decrypt(row.api_key_blob, associated_data=associated_data(row.id))

    async with api.app.state.sitemanager_factory.acquire() as bundle:
        await bundle.connection._late.settle("api_key")
        assert bundle.connection._late.get("api_key") == "the-key"

    assert (await api.client.patch(where, json={"site_manager_api_key": "typed"})).status_code == 200
    async with api.app.state.sessionmaker() as session:
        assert stored_key(cipher, (await session.scalars(select(SiteManagerConnection))).one()) == ("typed", "")


async def test_a_cloud_key_that_cannot_be_read_says_so(api):
    where = "/v1/sitemanager/connection"
    wrong = {"name": "cloud", "site_manager_api_key_ref": "op://Home/Nothing/key"}
    answer = await api.client.post(where, json=wrong)
    assert answer.status_code == 422 and "1Password found no such item" in answer.text and "Nothing" not in answer.text
    for neither_or_both in ({}, {"site_manager_api_key": "x", "site_manager_api_key_ref": TOKEN_AT}):
        assert (await api.client.post(where, json={"name": "cloud"} | neither_or_both)).status_code == 422

    await api.client.post("/admin/sitemanager/create", data=wrong | {"site_manager_api_key_ref": TOKEN_AT})
    api.vault.down = True
    probe = await api.client.post(f"{where}/probe")
    assert probe.status_code == 503 and "The API key could not be read from 1Password" in probe.json()["message"]


async def test_a_probe_that_works_with_a_replaced_cloud_key_replaces_the_cached_one(api):
    await api.client.post("/v1/sitemanager/connection", json={"name": "cloud", "site_manager_api_key_ref": TOKEN_AT})
    factory = api.app.state.sitemanager_factory

    async def key_after(probes):
        for _ in range(probes):
            async with factory.isolated() as probe:
                await probe.connection._late.settle("api_key")
        async with factory.acquire() as bundle:
            await bundle.connection._late.settle("api_key")
            return bundle, bundle.connection._late.get("api_key")

    first, key = await key_after(probes=0)
    assert (await key_after(probes=1))[0] is first and key == "the-key"
    api.vault.values[TOKEN_AT] = "replaced"
    assert (await key_after(probes=1))[1] == "replaced"


# -- signing in to the vault ------------------------------------------------------


def test_the_token_comes_from_a_setting_or_a_file(tmp_path, monkeypatch):
    monkeypatch.delenv(TOKEN, raising=False)
    assert not LoginVault.from_environment().signed_in
    file = tmp_path / "token"
    file.write_text("ops_x\n")
    monkeypatch.setenv(f"{TOKEN}_FILE", str(file))
    assert LoginVault.from_environment()._token == "ops_x"
    file.write_text("\n")
    with pytest.raises(RuntimeError, match="is empty"):
        LoginVault.from_environment()
    monkeypatch.setenv(f"{TOKEN}_FILE", str(tmp_path / "none"))
    with pytest.raises(RuntimeError, match="cannot be read"):
        LoginVault.from_environment()
    monkeypatch.setenv(TOKEN, "ops_y")
    with pytest.raises(RuntimeError, match="not both"):
        LoginVault.from_environment()
