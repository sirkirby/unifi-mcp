"""Unit tests for Access URL path-segment validation and manager call sites."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from unifi_core.access.managers.connection_manager import AccessConnectionManager
from unifi_core.access.managers.credential_manager import CredentialManager
from unifi_core.access.managers.device_manager import DeviceManager
from unifi_core.access.managers.door_manager import DoorManager
from unifi_core.access.managers.event_manager import EventManager
from unifi_core.access.managers.policy_manager import PolicyManager
from unifi_core.access.managers.visitor_manager import VisitorManager
from unifi_core.request_paths import InvalidRequestPathError

VALID_IDS: list[str] = [
    "550e8400-e29b-41d4-a716-446655440000",
    "door-1",
    "policy_default_01",
    "CredABC123",
    "0123456789abcdef01234567",
    "a",
]

EMPTY_OR_NON_STRING_IDS: list[Any] = [
    "",
    " ",
    "   \t\n  ",
    None,
    12345,
    ["door-1"],
]

UNSAFE_PAYLOADS: list[str] = [
    "..",
    "../",
    "../admin",
    "../../etc/passwd",
    "door/1",
    "door\\1",
    "%2e%2e",
    "%2e%2e%2fadmin",
    "door-1?admin=true",
    "door-1#fragment",
    "door-1;jsessionid=abc",
    "door-1\x00",
    "door-1\n",
    " door-1",
    "door-1 ",
    "door 1",
    "door.1",
]

UNSAFE_IDS: list[str] = [
    "dotdot",
    "dotdot_slash",
    "parent_segment",
    "etc_passwd",
    "forward_slash",
    "backslash",
    "percent_dotdot",
    "percent_traversal",
    "query_injection",
    "fragment_injection",
    "semicolon_param",
    "null_byte",
    "trailing_newline",
    "leading_space",
    "trailing_space",
    "inner_space",
    "dot_char",
]


def _mock_cm(*, has_proxy: bool = True, has_api_client: bool = False) -> MagicMock:
    cm = MagicMock()
    cm.has_proxy = has_proxy
    cm.has_api_client = has_api_client
    cm.proxy_request = AsyncMock(return_value={"data": {"id": "ok", "name": "Test"}})
    cm.developer_request = AsyncMock(return_value={"id": "ok", "first_name": "Jane", "last_name": "Doe"})
    cm.extract_data = MagicMock(side_effect=lambda payload: payload.get("data"))
    cm.api_client = MagicMock()
    cm.api_client.get_doors = AsyncMock(return_value=[])
    cm.api_client.unlock_door = AsyncMock()
    cm.api_client.set_door_lock_rule = AsyncMock()
    return cm


# ---------------------------------------------------------------------------
# Shared helper: Access ids go through unifi_core.request_paths.object_id
# ---------------------------------------------------------------------------


class TestAccessIdsUseSharedValidator:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("payload", UNSAFE_PAYLOADS, ids=UNSAFE_IDS)
    async def test_rejection_is_the_shared_error_and_never_echoes_input(self, payload: str) -> None:
        mgr = PolicyManager(_mock_cm())
        with pytest.raises(InvalidRequestPathError, match=r"^Invalid policy id$") as exc_info:
            await mgr.get_policy(payload)
        assert payload not in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_empty_id_keeps_the_required_message(self) -> None:
        mgr = VisitorManager(_mock_cm())
        with pytest.raises(ValueError, match=r"^visitor_id is required$"):
            await mgr.get_visitor("")


# ---------------------------------------------------------------------------
# Sites outside the four id-taking managers
# ---------------------------------------------------------------------------


class TestDeviceRebootPathValidation:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("device_id", UNSAFE_PAYLOADS, ids=UNSAFE_IDS)
    async def test_rejects_unsafe_device_id_before_dispatch(self, device_id: str) -> None:
        cm = _mock_cm()
        with pytest.raises(InvalidRequestPathError):
            await DeviceManager(cm).apply_reboot_device(device_id)
        cm.proxy_request.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unique_id_posts_its_own_path(self) -> None:
        cm = _mock_cm()
        await DeviceManager(cm).apply_reboot_device("f2c1a9e04b7d4c2e9a11")
        cm.proxy_request.assert_awaited_once_with("POST", "devices/f2c1a9e04b7d4c2e9a11/reboot")


class TestActivitySummaryDoorFilter:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("door_id", ["door-1&interval=1", "door-1#x", "../doors", "door 1"])
    async def test_rejects_door_id_that_would_change_the_query(self, door_id: str) -> None:
        cm = _mock_cm()
        with pytest.raises(InvalidRequestPathError):
            await EventManager(cm).get_activity_summary(door_id=door_id)
        cm.proxy_request.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_valid_door_id_is_appended(self) -> None:
        cm = _mock_cm()
        await EventManager(cm).get_activity_summary(door_id="550e8400-e29b-41d4-a716-446655440000")
        path = cm.proxy_request.await_args.args[1]
        assert path.endswith("&door_id=550e8400-e29b-41d4-a716-446655440000")


# ---------------------------------------------------------------------------
# Connection-manager backstop: every Access request path is checked
# ---------------------------------------------------------------------------


def _connected_cm() -> AccessConnectionManager:
    cm = AccessConnectionManager(host="access.example", username="admin", password="pw", api_key="token")
    session = MagicMock()
    session.request = MagicMock(side_effect=AssertionError("request must not be sent"))
    cm._proxy_session = session
    cm._proxy_available = True
    cm._csrf_token = "csrf"
    cm._api_session = session
    cm._api_client = MagicMock()
    cm._api_client_available = True
    return cm


RETARGETING_PATHS = [
    "credentials/../users/abc",
    "credentials/x/../../access_policies",
    "credentials/%2e%2e/users",
    "devices/abc;x/reboot",
    "doors\\..\\users",
    "doors#frag",
]


class TestConnectionManagerRefusesRetargetedPaths:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", RETARGETING_PATHS)
    @pytest.mark.parametrize("entry", ["proxy_request", "proxy_request_ulp", "proxy_request_users"])
    async def test_proxy_entry_points(self, entry: str, path: str) -> None:
        cm = _connected_cm()
        with pytest.raises(InvalidRequestPathError, match=r"^Invalid controller request path$"):
            await getattr(cm, entry)("DELETE", path)
        cm._proxy_session.request.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("path", RETARGETING_PATHS)
    async def test_developer_entry_point(self, path: str) -> None:
        cm = _connected_cm()
        with pytest.raises(InvalidRequestPathError, match=r"^Invalid controller request path$"):
            await cm.developer_request("DELETE", path, operation="Delete visitor")
        cm._api_session.request.assert_not_called()

    def test_query_strings_with_brackets_stay_allowed(self) -> None:
        from unifi_core.request_paths import is_safe_request_path

        assert is_safe_request_path("dashboard/locations?expand[]=location.thumbnail&expand[]=device.lock_state")
        assert is_safe_request_path("users/search?including_resource=true&page_num=1&expand=with_last_activity")


# ---------------------------------------------------------------------------
# DoorManager
# ---------------------------------------------------------------------------


class TestDoorManagerPathValidation:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("door_id", [*EMPTY_OR_NON_STRING_IDS, *UNSAFE_PAYLOADS])
    async def test_rejects_invalid_door_id_before_dispatch(self, door_id: Any) -> None:
        cm_proxy = _mock_cm(has_proxy=True, has_api_client=False)
        mgr_proxy = DoorManager(cm_proxy)

        for call in (
            lambda: mgr_proxy.get_door(door_id),
            lambda: mgr_proxy.get_door_status(door_id),
            lambda: mgr_proxy.unlock_door(door_id),
            lambda: mgr_proxy.apply_unlock_door(door_id),
            lambda: mgr_proxy.lock_door(door_id),
            lambda: mgr_proxy.apply_lock_door(door_id),
        ):
            with pytest.raises(ValueError):
                await call()

        cm_proxy.proxy_request.assert_not_awaited()

        cm_api = _mock_cm(has_proxy=False, has_api_client=True)
        mgr_api = DoorManager(cm_api)
        for call in (
            lambda: mgr_api.get_door(door_id),
            lambda: mgr_api.apply_unlock_door(door_id),
            lambda: mgr_api.apply_lock_door(door_id),
        ):
            with pytest.raises(ValueError):
                await call()

        cm_api.api_client.get_doors.assert_not_awaited()
        cm_api.api_client.unlock_door.assert_not_awaited()
        cm_api.api_client.set_door_lock_rule.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("door_id", ["550e8400-e29b-41d4-a716-446655440000", "door_main-01"])
    async def test_accepts_valid_door_id_across_operations(self, door_id: str) -> None:
        cm = _mock_cm(has_proxy=True, has_api_client=False)
        cm.proxy_request.return_value = {
            "data": {"locations": [{"id": door_id, "name": "Front Door", "lock_relay_status": "locked"}]}
        }
        mgr = DoorManager(cm)

        assert (await mgr.get_door(door_id))["id"] == door_id
        assert (await mgr.unlock_door(door_id, duration=3))["door_id"] == door_id
        assert (await mgr.lock_door(door_id))["door_id"] == door_id

        cm.proxy_request.reset_mock()
        cm.proxy_request.return_value = {}
        assert (await mgr.apply_unlock_door(door_id, duration=4))["result"] == "success"
        cm.proxy_request.assert_awaited_once_with("PUT", f"dashboard/locations/{door_id}/unlock", json={"duration": 4})

        cm.proxy_request.reset_mock()
        assert (await mgr.apply_lock_door(door_id))["result"] == "success"
        cm.proxy_request.assert_awaited_once_with("PUT", f"dashboard/locations/{door_id}/lock")


# ---------------------------------------------------------------------------
# PolicyManager
# ---------------------------------------------------------------------------


class TestPolicyManagerPathValidation:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy_id", [*EMPTY_OR_NON_STRING_IDS, *UNSAFE_PAYLOADS])
    async def test_rejects_invalid_policy_id_before_dispatch(self, policy_id: Any) -> None:
        cm = _mock_cm(has_proxy=True)
        mgr = PolicyManager(cm)

        for call in (
            lambda: mgr.get_policy(policy_id),
            lambda: mgr.update_policy(policy_id, {"name": "Updated"}),
            lambda: mgr.apply_update_policy(policy_id, {"name": "Updated"}),
        ):
            with pytest.raises(ValueError):
                await call()

        cm.proxy_request.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("policy_id", ["550e8400-e29b-41d4-a716-446655440000", "pol_01-abc"])
    async def test_accepts_valid_policy_id_across_operations(self, policy_id: str) -> None:
        cm = _mock_cm(has_proxy=True)
        policy = {"unique_id": policy_id, "name": "Default"}

        async def answer(method, path, json=None):
            policy.update(json or {})
            return {"data": dict(policy)}

        cm.proxy_request.side_effect = answer
        mgr = PolicyManager(cm)

        assert (await mgr.get_policy(policy_id))["unique_id"] == policy_id
        cm.proxy_request.assert_awaited_with("GET", f"access_policy/{policy_id}")

        preview = await mgr.update_policy(policy_id, {"name": "Renamed"})
        assert preview["policy_id"] == policy_id

        result = await mgr.apply_update_policy(policy_id, {"name": "Renamed"})
        assert result["result"] == "success"
        cm.proxy_request.assert_any_await("PUT", f"access_policy/{policy_id}", json={"name": "Renamed"})


# ---------------------------------------------------------------------------
# CredentialManager
# ---------------------------------------------------------------------------


class TestCredentialManagerPathValidation:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("credential_id", [*EMPTY_OR_NON_STRING_IDS, *UNSAFE_PAYLOADS])
    async def test_rejects_invalid_credential_id_before_dispatch(self, credential_id: Any) -> None:
        cm = _mock_cm(has_proxy=True)
        mgr = CredentialManager(cm)

        for call in (
            lambda: mgr.get_credential(credential_id),
            lambda: mgr.revoke_credential(credential_id),
            lambda: mgr.apply_revoke_credential(credential_id),
        ):
            with pytest.raises(ValueError):
                await call()

        cm.proxy_request.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("credential_id", ["550e8400-e29b-41d4-a716-446655440000", "cred_01-xyz"])
    async def test_accepts_valid_credential_id_across_operations(self, credential_id: str) -> None:
        cm = _mock_cm(has_proxy=True)
        cm.proxy_request.return_value = {"data": {"id": credential_id, "type": "nfc"}}
        mgr = CredentialManager(cm)

        assert (await mgr.get_credential(credential_id))["id"] == credential_id
        cm.proxy_request.assert_awaited_with("GET", f"credentials/{credential_id}")

        preview = await mgr.revoke_credential(credential_id)
        assert preview["credential_id"] == credential_id

        cm.proxy_request.reset_mock()
        cm.proxy_request.return_value = {}
        result = await mgr.apply_revoke_credential(credential_id)
        assert result["result"] == "success"
        cm.proxy_request.assert_awaited_once_with("DELETE", f"credentials/{credential_id}")


# ---------------------------------------------------------------------------
# VisitorManager
# ---------------------------------------------------------------------------


class TestVisitorManagerPathValidation:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("visitor_id", [*EMPTY_OR_NON_STRING_IDS, *UNSAFE_PAYLOADS])
    async def test_rejects_invalid_visitor_id_before_dispatch(self, visitor_id: Any) -> None:
        cm = _mock_cm(has_proxy=False, has_api_client=True)
        mgr = VisitorManager(cm)

        for call in (
            lambda: mgr.get_visitor(visitor_id),
            lambda: mgr.delete_visitor(visitor_id),
            lambda: mgr.apply_delete_visitor(visitor_id),
        ):
            with pytest.raises(ValueError):
                await call()

        cm.developer_request.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("visitor_id", ["550e8400-e29b-41d4-a716-446655440000", "vis_01-abc"])
    async def test_accepts_valid_visitor_id_across_operations(self, visitor_id: str) -> None:
        cm = _mock_cm(has_proxy=False, has_api_client=True)
        cm.developer_request.return_value = {"id": visitor_id, "first_name": "Jane", "last_name": "Doe"}
        mgr = VisitorManager(cm)

        assert (await mgr.get_visitor(visitor_id))["id"] == visitor_id
        cm.developer_request.assert_awaited_with("GET", f"visitors/{visitor_id}", operation="Get visitor")

        preview = await mgr.delete_visitor(visitor_id)
        assert preview["visitor_id"] == visitor_id

        cm.developer_request.reset_mock()
        cm.developer_request.return_value = None
        result = await mgr.apply_delete_visitor(visitor_id)
        assert result == {"visitor_id": visitor_id, "action": "delete", "result": "success"}
        cm.developer_request.assert_awaited_once_with("DELETE", f"visitors/{visitor_id}", operation="Delete visitor")
