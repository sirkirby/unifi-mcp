"""Client writes that create a user record, and the settings read back from it.

A host with a static address that never asks for DHCP is listed by
``/stat/sta`` with an ``_id``, but the user table has no such record:
``/stat/user/<mac>`` answers ``api.err.UnknownUser`` and a PUT to that ``_id``
is refused with ``api.err.IdInvalid``. Such a write must create the record. A
new record that already holds the address the client is using is refused too
(``api.err.FixedIpAlreadyUsedByClient``), so the settings follow in a PUT.

A client that has never connected is in neither list. Its record is created
only on request.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiounifi.errors import AiounifiException, RequestError, ResponseError
from unifi_core.exceptions import UniFiNotFoundError, UniFiOperationError
from unifi_core.network.managers.client_manager import ClientManager
from unifi_core.operation_gate import WriteRequestTimeout

MAC = "aa:bb:cc:dd:ee:ff"
NETWORKS = [
    {"_id": "lan", "name": "LAN", "purpose": "corporate", "ip_subnet": "10.0.0.1/24"},
    {"_id": "iot", "name": "IoT", "purpose": "corporate", "ip_subnet": "10.20.0.1/24"},
    {"_id": "guest", "name": "Visitors", "purpose": "guest", "ip_subnet": "10.30.0.1/24"},
    {"_id": "wan", "name": "Internet", "purpose": "wan"},
    {"_id": "vpn", "name": "Road warriors", "purpose": "remote-user-vpn"},
]


def _controller_error(code: str) -> AiounifiException:
    return AiounifiException({"meta": {"rc": "error", "msg": code}, "data": []})


class FakeController:
    """A user table beside a live list that invents an ``_id`` for a client without a record."""

    def __init__(
        self,
        *,
        record=None,
        hostname="server",
        store=lambda body: body,
        stale_reads=0,
        lookup_error=None,
        put_error=None,
        connected=True,
    ):
        self.record = record
        self.connected = connected
        self.store = store
        self.stale_reads = stale_reads
        self.lookup_error = lookup_error
        self.put_error = put_error
        self.writes = []
        live = {"mac": MAC, "_id": record["_id"] if record else "live-only", "noted": False, "network_id": "lan"}
        self.live = {**live, **({"hostname": hostname} if hostname else {})}

    async def request(self, req):
        if req.method in ("post", "put"):
            self.writes.append((req.method, req.path, req.data))
        if req.path == "/rest/networkconf":
            return NETWORKS
        if req.path.startswith("/stat/user/"):
            if self.lookup_error is not None:
                raise self.lookup_error
            if self.record is None:
                raise _controller_error("api.err.UnknownUser")
            # Like the real endpoint, an online client's reply carries the network it is on now.
            return [{**self.record, "network_id": self.live["network_id"]}]
        if req.path == "/rest/user" and req.method == "post":
            if "fixed_ip" in req.data:
                raise _controller_error("api.err.FixedIpAlreadyUsedByClient")
            self.record = {"_id": "created", **self.store(req.data)}
            return [self.record]
        if req.path.startswith("/rest/user/"):
            if req.method == "put" and req.data.get("local_dns_record_enabled") and not req.data.get("use_fixedip"):
                raise _controller_error("api.err.LocalDnsRecordRequiresFixedIp")
            if self.record is None or req.path != f"/rest/user/{self.record['_id']}":
                if req.method == "put":
                    raise _controller_error("api.err.IdInvalid")
                return []
            if req.method == "put":
                if self.put_error is not None:
                    raise self.put_error
                self.record = {**self.record, **self.store(req.data)}
            elif self.stale_reads:
                self.stale_reads -= 1
                return []
            return [self.record]
        if req.path.startswith("/upd/user/"):
            raise _controller_error("api.err.IdInvalid")
        raise AssertionError(f"unexpected request {req.method} {req.path}")

    def manager(self) -> ClientManager:
        conn = MagicMock()
        conn.site = "default"
        conn.has_api_key = False
        conn.get_cached = MagicMock(return_value=None)
        conn.ensure_connected = AsyncMock(return_value=True)
        conn.refresh_handler = AsyncMock(return_value=True)
        conn.controller.clients.values.return_value = (
            [SimpleNamespace(mac=MAC, raw=self.live)] if self.connected else []
        )
        listed = [SimpleNamespace(mac=MAC, raw=self.record)] if self.record else []
        conn.controller.clients_all.values.return_value = listed or [
            SimpleNamespace(mac="02:00:00:00:00:01", raw={"mac": "02:00:00:00:00:01", "_id": "other"})
        ]
        conn.request = AsyncMock(side_effect=self.request)
        return ClientManager(conn, readback_sleep=AsyncMock())


@pytest.mark.asyncio
@pytest.mark.parametrize("hostname", ["server", None])
async def test_a_fixed_ip_creates_the_missing_record_then_reserves(hostname):
    """The hostname is not saved as the name: that would keep an old hostname as an alias."""
    controller = FakeController(hostname=hostname)

    assert await controller.manager().set_client_ip_settings(MAC.upper(), use_fixedip=True, fixed_ip="10.0.0.50")

    assert controller.writes == [
        ("post", "/rest/user", {"mac": MAC, "noted": True}),
        (
            "put",
            "/rest/user/created",
            {"use_fixedip": True, "fixed_ip": "10.0.0.50", "network_id": "lan", "noted": True},
        ),
    ]


def _unnoted_without_a_name(body):
    """The controller saves a POST without a name unnoted, although it asked for noted."""
    return {**body, "noted": False} if "mac" in body and "name" not in body else body


@pytest.mark.asyncio
async def test_the_settings_write_marks_the_new_record_noted():
    """A client with a fixed IP is noted everywhere else the tool sets one."""
    controller = FakeController(store=_unnoted_without_a_name)

    assert await controller.manager().set_client_ip_settings(MAC, use_fixedip=True, fixed_ip="10.0.0.50")
    assert controller.record["noted"] is True


@pytest.mark.asyncio
async def test_a_record_the_controller_keeps_unnoted_is_not_an_error():
    """Marking it noted is best effort: some controllers keep it unnoted and still honour its settings."""
    controller = FakeController(store=lambda body: {key: value for key, value in body.items() if key != "noted"})

    assert await controller.manager().set_client_ip_settings(MAC, use_fixedip=True, fixed_ip="10.0.0.50")
    assert controller.record["fixed_ip"] == "10.0.0.50"
    assert "noted" not in controller.record


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "dns",
    [
        {"local_dns_record_enabled": True, "local_dns_record": "server.example"},
        {"local_dns_record": "server.example"},
        {"use_fixedip": True, "local_dns_record": "server.example"},
        {"use_fixedip": True},
    ],
    ids=["enabled", "name-only", "flag-without-address", "flag-alone"],
)
async def test_a_dns_record_without_a_fixed_ip_is_refused_before_any_write(dns):
    """The controller refuses a local DNS record without a fixed IP, which a client with no record cannot have."""
    controller = FakeController()

    with pytest.raises(ValueError, match="fixed IP"):
        await controller.manager().set_client_ip_settings(MAC, **dns)
    assert controller.writes == []


@pytest.mark.asyncio
async def test_a_dns_record_with_a_fixed_ip_creates_the_missing_record():
    controller = FakeController()

    assert await controller.manager().set_client_ip_settings(
        MAC, fixed_ip="10.0.0.50", local_dns_record_enabled=True, local_dns_record="server.example"
    )
    assert controller.writes[0] == ("post", "/rest/user", {"mac": MAC, "noted": True})
    assert controller.record["local_dns_record"] == "server.example"


@pytest.mark.asyncio
async def test_a_rename_creates_the_missing_record():
    controller = FakeController()
    manager = controller.manager()

    assert await manager.rename_client(MAC, "printer") is True

    assert controller.writes == [("post", "/rest/user", {"mac": MAC, "noted": True, "name": "printer"})]
    manager._connection._invalidate_cache.assert_called_once_with("clients")


@pytest.mark.asyncio
async def test_clearing_the_name_of_a_client_without_a_record_creates_nothing():
    controller = FakeController()

    assert await controller.manager().rename_client(MAC, "") is True
    assert controller.writes == []


@pytest.mark.asyncio
async def test_a_client_with_a_record_is_still_updated_in_place():
    controller = FakeController(record={"_id": "u1", "mac": MAC, "noted": True})
    manager = controller.manager()

    await manager.rename_client(MAC, "printer")
    await manager.set_client_ip_settings(MAC, fixed_ip="10.0.0.50")

    assert {(method, path) for method, path, _ in controller.writes} == {("put", "/rest/user/u1")}


@pytest.mark.asyncio
async def test_a_reservation_on_another_network_is_verified_against_the_saved_record():
    """The per-MAC reply shows the network the client is on now, not the reservation's."""
    controller = FakeController()

    assert await controller.manager().set_client_ip_settings(MAC, fixed_ip="10.20.0.50") is True
    assert controller.record["network_id"] == "iot"


@pytest.mark.asyncio
async def test_a_created_record_that_shows_up_late_is_confirmed():
    controller = FakeController(stale_reads=2)
    manager = controller.manager()

    assert await manager.rename_client(MAC, "printer") is True
    assert manager._readback_sleep.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("store", "field"),
    [
        (lambda body: {k: v for k, v in body.items() if k != "fixed_ip"}, "fixed_ip"),
        (lambda body: {**body, "use_fixedip": False}, "use_fixedip"),
    ],
    ids=["dropped", "changed"],
)
async def test_settings_the_new_record_does_not_hold_are_an_error(store, field):
    controller = FakeController(store=store)

    with pytest.raises(UniFiOperationError, match=field):
        await controller.manager().set_client_ip_settings(MAC, fixed_ip="10.0.0.50")


@pytest.mark.asyncio
async def test_a_record_missing_after_the_create_is_an_error():
    controller = FakeController(stale_reads=99)

    with pytest.raises(UniFiOperationError, match="does not list it"):
        await controller.manager().rename_client(MAC, "printer")


@pytest.mark.asyncio
async def test_nothing_is_reserved_when_the_new_record_never_shows_up():
    controller = FakeController(stale_reads=99, hostname=None)

    with pytest.raises(UniFiOperationError, match="does not list it"):
        await controller.manager().set_client_ip_settings(MAC, fixed_ip="10.0.0.50")
    assert [method for method, _, _ in controller.writes] == ["post"]


@pytest.mark.asyncio
async def test_turning_settings_off_creates_no_record():
    """Without a record there is no reservation or DNS name to turn off."""
    controller = FakeController()

    assert await controller.manager().set_client_ip_settings(MAC, use_fixedip=False, local_dns_record_enabled=False)
    assert controller.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [_controller_error("api.err.Busy"), RuntimeError("boom"), ResponseError("Call https://c/x received 429: b''")],
)
async def test_an_unanswered_lookup_never_creates_a_record(error):
    """Only the controller's own "unknown" proves the record is missing."""
    controller = FakeController(lookup_error=error)
    manager = controller.manager()

    assert await manager.lacks_user_record(MAC) is False
    with pytest.raises(type(error)):
        await manager.rename_client(MAC, "printer")
    assert controller.writes == []


@pytest.mark.asyncio
async def test_lacks_user_record():
    assert await FakeController().manager().lacks_user_record(MAC) is True
    assert await FakeController(record={"_id": "u1", "mac": MAC}).manager().lacks_user_record(MAC) is False


@pytest.mark.asyncio
async def test_an_update_returns_the_values_it_replaced_not_the_cached_ones():
    """The note was changed in the UniFi page after the client lists were read."""
    controller = FakeController(record={"_id": "u1", "mac": MAC, "name": "printer", "note": "cached"})
    manager = controller.manager()
    controller.record = {**controller.record, "note": "newer"}

    assert await manager.update_client(MAC, note="mine") == {"note": "newer"}
    assert await manager.update_client(MAC, name="tv", note="") == {"name": "printer", "note": "mine"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("changes", "sent"),
    [
        ({"name": " tv ", "note": " On the wall mount\n"}, {"name": " tv ", "note": " On the wall mount\n"}),
        ({"note": ""}, {"note": ""}),
        ({"name": "tv", "note": "On the wall mount"}, {"name": "tv", "note": "On the wall mount"}),
        ({"note": "x" * 1000}, {"note": "x" * 1000}),
    ],
)
async def test_an_update_sends_only_the_given_fields(changes, sent):
    controller = FakeController(record={"_id": "u1", "mac": MAC, "name": "printer", "note": "old"})

    assert await controller.manager().update_client(MAC, **changes) == {
        field: {"name": "printer", "note": "old"}[field] for field in changes
    }
    assert controller.writes == [("put", "/rest/user/u1", sent)]
    assert controller.record == {"_id": "u1", "mac": MAC, "name": "printer", "note": "old", **sent}


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [{}, {"note": "x" * 1001}])
async def test_an_update_that_cannot_work_is_refused_before_any_request(changes):
    controller = FakeController(record={"_id": "u1", "mac": MAC})
    manager = controller.manager()

    with pytest.raises(ValueError, match="a note or both|at most 1000"):
        await manager.update_client(MAC, **changes)
    manager._connection.request.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [None, "tv"])
async def test_a_note_creates_the_missing_record(name):
    controller = FakeController()

    previous = await controller.manager().update_client(MAC, name=name, note="On the wall mount")
    assert set(previous.values()) == {""}
    assert [method for method, _, _ in controller.writes] == ["post", "put"]
    assert (controller.record.get("name"), controller.record["note"]) == (name, "On the wall mount")


@pytest.mark.asyncio
async def test_clearing_fields_of_a_client_without_a_record_creates_nothing():
    controller = FakeController()

    assert await controller.manager().update_client(MAC, name="", note="") == {"name": "", "note": ""}
    assert controller.writes == []


@pytest.mark.asyncio
async def test_a_cleared_note_may_be_left_out_of_the_record_but_a_lost_one_is_an_error():
    record = {"_id": "u1", "mac": MAC}
    controller = FakeController(record=record, store=lambda body: {k: v for k, v in body.items() if k != "note"})

    assert await controller.manager().update_client(MAC, note="") == {"note": ""}
    with pytest.raises(UniFiOperationError, match="note"):
        await controller.manager().update_client(MAC, note="On the wall mount")


@pytest.mark.asyncio
async def test_a_reservation_waits_for_a_new_record_that_shows_up_late():
    controller = FakeController(stale_reads=2)
    manager = controller.manager()

    assert await manager.set_client_ip_settings(MAC, fixed_ip="10.0.0.50") is True
    assert [method for method, _, _ in controller.writes] == ["post", "put"]
    # Once for the new record, once for what was saved on it.
    assert manager._connection._invalidate_cache.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "named"),
    [(_controller_error("api.err.InvalidFixedIP"), "api.err.InvalidFixedIP"), (RuntimeError("boom"), "RuntimeError")],
)
async def test_settings_refused_after_the_create_say_the_record_exists(error, named):
    controller = FakeController(put_error=error)

    with pytest.raises(UniFiOperationError, match="was created") as caught:
        await controller.manager().set_client_ip_settings(MAC, fixed_ip="10.0.0.50")
    assert named in str(caught.value)
    assert caught.value.__cause__ is error


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [ConnectionResetError(), TimeoutError(), RequestError("lost reply")])
async def test_lost_update_reply_does_not_send_a_second_put(error):
    controller = FakeController(record={"_id": "saved", "mac": MAC}, put_error=error)
    with pytest.raises(UniFiOperationError, match="uncertain"):
        await controller.manager().update_client(MAC, note="new")
    assert controller.writes == [("put", "/rest/user/saved", {"note": "new"})]


@pytest.mark.asyncio
async def test_lost_update_reply_can_be_verified_without_replaying():
    controller = FakeController(record={"_id": "saved", "mac": MAC, "name": "before"})
    manager = controller.manager()

    async def lose_reply(req):
        result = await controller.request(req)
        if req.method == "put":
            raise ConnectionResetError()
        return result

    manager._connection.request.side_effect = lose_reply
    assert await manager.update_client(MAC, name="after") == {"name": "before"}
    assert controller.writes == [("put", "/rest/user/saved", {"name": "after"})]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [404, 405, 403, 429, 503])
async def test_only_an_unsupported_put_uses_the_legacy_route(status):
    controller = FakeController(record={"_id": "saved", "mac": MAC})
    manager = controller.manager()
    paths = []

    async def legacy(req):
        if req.method == "put":
            paths.append(req.path)
            if req.path == "/rest/user/saved":
                raise ResponseError(f"Call https://controller.invalid/path received {status} error")
            controller.record.update(req.data)
            return []
        return await controller.request(req)

    manager._connection.request.side_effect = legacy
    if status in {404, 405}:
        assert await manager.update_client(MAC, note="new") == {"note": ""}
        assert paths == ["/rest/user/saved", "/upd/user/saved"]
    else:
        with pytest.raises(ResponseError):
            await manager.update_client(MAC, note="new")
        assert paths == ["/rest/user/saved"]


@pytest.mark.asyncio
async def test_settings_use_the_saved_id_even_when_the_live_id_differs():
    controller = FakeController(record={"_id": "saved", "mac": MAC, "noted": True})
    controller.live["_id"] = "live"
    assert await controller.manager().set_client_ip_settings(MAC, local_dns_record_enabled=False)
    assert controller.writes == [
        ("put", "/rest/user/saved", {"local_dns_record_enabled": False, "local_dns_record": ""})
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("record", "change", "field"),
    [
        ({"local_dns_record_enabled": True}, {"local_dns_record_enabled": False}, "local_dns_record_enabled"),
        ({"use_fixedip": True}, {"use_fixedip": False}, "use_fixedip"),
        (
            {"local_dns_record": "old.invalid"},
            {"use_fixedip": True, "local_dns_record": "new.invalid"},
            "local_dns_record",
        ),
    ],
)
async def test_existing_client_settings_must_be_saved(record, change, field):
    controller = FakeController(record={"_id": "saved", "mac": MAC, "noted": True, **record}, store=lambda body: {})
    with pytest.raises(UniFiOperationError, match=field):
        await controller.manager().set_client_ip_settings(MAC, **change)
    assert len(controller.writes) == 1


@pytest.mark.asyncio
async def test_cleared_settings_can_disappear_from_the_saved_record():
    controller = FakeController(record={"_id": "saved", "mac": MAC, "noted": True}, store=lambda body: {})
    assert await controller.manager().set_client_ip_settings(MAC, use_fixedip=False, local_dns_record_enabled=False)
    assert len(controller.writes) == 1


@pytest.mark.asyncio
async def test_exhausted_write_budget_is_propagated_without_another_request():
    controller = FakeController(record={"_id": "saved", "mac": MAC}, put_error=WriteRequestTimeout("expired"))
    manager = controller.manager()
    with pytest.raises(WriteRequestTimeout):
        await manager.update_client(MAC, note="new")
    assert controller.writes == [("put", "/rest/user/saved", {"note": "new"})]
    assert manager._connection.request.await_args.args[0].method == "put"


@pytest.mark.asyncio
async def test_existing_reservation_verifies_the_saved_network_after_a_stale_read():
    controller = FakeController(record={"_id": "saved", "mac": MAC, "noted": True}, stale_reads=1)
    manager = controller.manager()
    manager.resolve_fixed_ip_network = AsyncMock(return_value={"network_id": "other"})
    assert await manager.set_client_ip_settings(MAC, fixed_ip="192.0.2.50")
    assert controller.record["network_id"] == "other"
    assert manager._readback_sleep.await_count == 1


@pytest.mark.asyncio
async def test_an_update_refuses_a_client_the_controller_does_not_know():
    controller = FakeController(connected=False)

    with pytest.raises(UniFiNotFoundError):
        await controller.manager().update_client(MAC, name="printer")
    assert controller.writes == []


@pytest.mark.asyncio
async def test_a_client_that_never_connected_is_created_on_request():
    controller = FakeController(connected=False)

    assert await controller.manager().update_client("AA-BB-CC-DD-EE-FF", name="printer", create_if_missing=True) == {
        "name": ""
    }
    assert controller.writes == [("post", "/rest/user", {"mac": MAC, "noted": True, "name": "printer"})]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mac", "name", "message"),
    [
        ("printer", "printer", "MAC address is not valid"),
        (MAC, " ", "name is required"),
        (MAC, None, "name is required"),
    ],
    ids=["invalid-mac", "blank-name", "no-name"],
)
async def test_a_client_is_not_created_without_a_mac_and_a_name(mac, name, message):
    controller = FakeController(connected=False)

    with pytest.raises(ValueError, match=message):
        await controller.manager().update_client(mac, name=name, note="spare", create_if_missing=True)
    assert controller.writes == []


@pytest.mark.asyncio
async def test_a_client_is_not_created_when_the_lookup_gives_no_answer():
    controller = FakeController(connected=False, lookup_error=_controller_error("api.err.Busy"))

    with pytest.raises(UniFiOperationError):
        await controller.manager().update_client(MAC, name="printer", create_if_missing=True)
    assert controller.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("override", "sent"),
    [
        (
            {"virtual_network_override_enabled": True, "virtual_network_override_id": "iot"},
            {"virtual_network_override_enabled": True, "virtual_network_override_id": "iot"},
        ),
        (
            {"virtual_network_override_id": "iot"},
            {"virtual_network_override_enabled": True, "virtual_network_override_id": "iot"},
        ),
        ({"virtual_network_override_enabled": False}, {"virtual_network_override_enabled": False}),
    ],
    ids=["enabled", "network-only", "disabled"],
)
async def test_a_network_override_sends_only_its_own_fields(override, sent):
    controller = FakeController(record={"_id": "u1", "mac": MAC, "noted": True})

    assert await controller.manager().set_client_ip_settings(MAC, **override) is True
    assert controller.writes[-1] == ("put", "/rest/user/u1", sent)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("network_id", "message"),
    [
        (None, "network id is required"),
        ("gone", "No network with id gone"),
        ("guest", "not a corporate network"),
        ("wan", "not a corporate network"),
        ("vpn", "not a corporate network"),
    ],
)
async def test_an_unsuitable_override_network_is_refused_before_any_write(network_id, message):
    controller = FakeController(record={"_id": "u1", "mac": MAC, "noted": True})

    with pytest.raises(ValueError, match=message):
        await controller.manager().set_client_ip_settings(
            MAC, virtual_network_override_enabled=True, virtual_network_override_id=network_id
        )
    assert controller.writes == []


@pytest.mark.asyncio
async def test_an_override_the_saved_record_does_not_hold_is_an_error():
    controller = FakeController(
        record={"_id": "u1", "mac": MAC, "noted": True},
        store=lambda body: {k: v for k, v in body.items() if k != "virtual_network_override_id"},
    )

    with pytest.raises(UniFiOperationError, match="virtual_network_override_id"):
        await controller.manager().set_client_ip_settings(MAC, virtual_network_override_id="iot")


@pytest.mark.asyncio
async def test_a_fixed_ip_set_with_an_override_must_be_in_the_override_network():
    """A reservation outside the client's network is saved but never applied."""
    controller = FakeController(record={"_id": "u1", "mac": MAC, "noted": True})

    with pytest.raises(ValueError, match="not in network 'IoT'"):
        await controller.manager().set_client_ip_settings(MAC, fixed_ip="10.0.0.50", virtual_network_override_id="iot")
    assert controller.writes == []


@pytest.mark.asyncio
async def test_explicit_fixed_ip_network_must_agree_with_an_override():
    controller = FakeController(record={"_id": "u1", "mac": MAC, "noted": True})

    with pytest.raises(ValueError, match="fixed IP network"):
        await controller.manager().set_client_ip_settings(
            MAC, fixed_ip="10.0.0.50", network_id="lan", virtual_network_override_id="iot"
        )
    assert controller.writes == []


@pytest.mark.asyncio
async def test_explicit_fixed_ip_network_can_match_an_override():
    controller = FakeController(record={"_id": "u1", "mac": MAC, "noted": True})

    assert await controller.manager().set_client_ip_settings(
        MAC, fixed_ip="10.20.0.50", network_id="iot", virtual_network_override_id="iot"
    )
    assert controller.record["fixed_ip"] == "10.20.0.50"
    assert controller.record["network_id"] == controller.record["virtual_network_override_id"] == "iot"


@pytest.mark.asyncio
async def test_an_override_is_refused_while_the_saved_fixed_ip_is_outside_its_network():
    record = {"_id": "u1", "mac": MAC, "noted": True, "use_fixedip": True, "fixed_ip": "10.0.0.50"}
    controller = FakeController(record=record)

    with pytest.raises(ValueError, match="not in network 'IoT'"):
        await controller.manager().set_client_ip_settings(MAC, virtual_network_override_id="iot")
    assert controller.writes == []


@pytest.mark.asyncio
async def test_an_override_can_release_the_fixed_ip_in_the_same_call():
    record = {"_id": "u1", "mac": MAC, "noted": True, "use_fixedip": True, "fixed_ip": "10.0.0.50"}
    controller = FakeController(record=record)

    assert await controller.manager().set_client_ip_settings(MAC, use_fixedip=False, virtual_network_override_id="iot")
    assert controller.record["use_fixedip"] is False
    assert controller.record["virtual_network_override_enabled"] is True


@pytest.mark.asyncio
async def test_an_override_creates_the_missing_record():
    controller = FakeController()

    assert await controller.manager().set_client_ip_settings(MAC, virtual_network_override_id="iot") is True
    assert [method for method, _, _ in controller.writes] == ["post", "put"]
    assert controller.record["virtual_network_override_id"] == "iot"
