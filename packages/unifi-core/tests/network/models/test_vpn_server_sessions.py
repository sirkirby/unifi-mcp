"""Public remote-user VPN session model tests."""

from unifi_core.network.models.vpn import (
    VPNSERVERSESSION_MUTABLE_FIELDS,
    VPNSERVERSESSION_READ_ONLY_FIELDS,
    VpnServerSession,
    vpn_server_session_from_controller,
)


def test_all_session_fields_are_read_only() -> None:
    assert VPNSERVERSESSION_MUTABLE_FIELDS == frozenset()
    assert VPNSERVERSESSION_READ_ONLY_FIELDS == frozenset(VpnServerSession.model_fields)


def test_empty_or_unknown_session_fields_remain_unknown() -> None:
    assert vpn_server_session_from_controller(None).model_dump(exclude_none=True) == {}
    assert vpn_server_session_from_controller({}).model_dump(exclude_none=True) == {}
