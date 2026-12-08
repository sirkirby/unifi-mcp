"""Every Network tool with a risk class enforces it through the real permission decorator.

The tests come from testsupport/risk_class_enforcement.py and walk this app's
manifest; the Network-specific check below pins the tools it must find.
"""

from pathlib import Path

from risk_class_enforcement import (  # noqa: F401  (pytest collects the imported tests and hook)
    RiskApp,
    pytest_generate_tests,
    test_a_data_erasing_tool_is_refused_while_its_destructive_gate_is_closed,
    test_bypass_mode_never_confirms_on_the_callers_behalf,
    test_confirm_without_a_token_never_runs,
    test_the_manifest_walk_sees_the_classified_write_tools,
    test_the_preview_token_handshake_runs_once_for_the_previewed_arguments,
)

from unifi_network_mcp.categories import NETWORK_CATEGORY_MAP

RISK_APP = RiskApp(
    src=Path(__file__).resolve().parents[2] / "src" / "unifi_network_mcp",
    server_prefix="network",
    category_map=NETWORK_CATEGORY_MAP,
)


def test_the_manifest_classifies_the_expected_risk_tools():
    assert [entry["name"] for entry in RISK_APP.erasing_tools] == ["unifi_delete_backup", "unifi_forget_client"]
    assert {entry["name"] for entry in RISK_APP.risk_tools if entry["risk"] == "reachability"} == {
        "unifi_configure_port_aggregation",
        "unifi_configure_port_mirror",
        "unifi_delete_network",
        "unifi_delete_port_profile",
        "unifi_set_device_ip_settings",
        "unifi_set_outlet_state",
        "unifi_set_switch_port_profile",
        "unifi_update_device_radio",
        "unifi_update_network",
        "unifi_update_port_profile",
    }
