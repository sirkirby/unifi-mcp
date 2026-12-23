"""Tests for the relay-only support-bundle exclusion contract."""

from types import SimpleNamespace

import pytest
from unifi_mcp_relay.policy import (
    RELAY_EXCLUDED_ERROR,
    RELAY_EXCLUDED_TOOL_SUFFIXES,
    RELAY_NESTED_META_ERROR,
    RELAY_UNADVERTISED_TOOL_SUFFIXES,
    filter_relay_tools,
    filter_tool_index_result,
    is_relay_excluded_tool,
    is_relay_unadvertised_tool,
    relay_call_rejection,
)


def test_exclusion_contract_is_narrow_and_prefix_independent():
    assert RELAY_EXCLUDED_TOOL_SUFFIXES == ("_get_support_bundle", "_summarize_support_file")
    assert is_relay_excluded_tool("unifi_get_support_bundle")
    assert is_relay_excluded_tool("protect_get_support_bundle")
    assert is_relay_excluded_tool("access_get_support_bundle")
    assert not is_relay_excluded_tool("unifi_tool_index")
    assert not is_relay_excluded_tool("unifi_get_system_info")


def test_lazy_loaders_are_unadvertised_but_not_call_rejected():
    assert RELAY_UNADVERTISED_TOOL_SUFFIXES == ("_load_tools",)
    assert is_relay_unadvertised_tool("unifi_load_tools")
    assert is_relay_unadvertised_tool("drive_load_tools")
    assert not is_relay_unadvertised_tool("unifi_tool_index")
    assert not is_relay_unadvertised_tool("protect_batch")
    # The forwarder calls the loader itself, so policy does not reject it.
    assert relay_call_rejection("protect_load_tools", {"tools": ["protect_list_cameras"]}) is None


def test_catalog_and_tool_index_filters_drop_lazy_loaders_and_keep_other_meta_tools():
    catalog = [
        SimpleNamespace(name=name)
        for name in (
            "access_tool_index",
            "access_execute",
            "access_batch",
            "access_batch_status",
            "access_batch_cancel",
            "access_load_tools",
            "access_list_doors",
        )
    ]
    assert [tool.name for tool in filter_relay_tools(catalog)] == [
        "access_tool_index",
        "access_execute",
        "access_batch",
        "access_batch_status",
        "access_batch_cancel",
        "access_list_doors",
    ]

    result = filter_tool_index_result(
        {"tools": [{"name": "access_load_tools"}, {"name": "access_list_doors"}], "count": 2}
    )
    assert result == {"tools": [{"name": "access_list_doors"}], "count": 1}


def test_catalog_and_tool_index_filters_remove_only_support_tools():
    catalog = [
        SimpleNamespace(name="unifi_tool_index"),
        SimpleNamespace(name="unifi_get_support_bundle"),
        SimpleNamespace(name="unifi_list_devices"),
    ]
    assert [tool.name for tool in filter_relay_tools(catalog)] == ["unifi_tool_index", "unifi_list_devices"]

    result = filter_tool_index_result(
        {
            "tools": [
                {"name": "protect_tool_index"},
                {"name": "protect_get_support_bundle"},
                {"name": "protect_list_cameras"},
            ],
            "count": 3,
            "categories": ["devices"],
        }
    )
    assert result == {
        "tools": [{"name": "protect_tool_index"}, {"name": "protect_list_cameras"}],
        "count": 2,
        "categories": ["devices"],
    }


def test_direct_execute_and_every_batch_item_are_rejected():
    assert relay_call_rejection("access_get_support_bundle", {}) == RELAY_EXCLUDED_ERROR
    assert relay_call_rejection("unifi_summarize_support_file", {}) == RELAY_EXCLUDED_ERROR
    assert relay_call_rejection("unifi_read", {"tool": "unifi_summarize_support_file"}) == RELAY_EXCLUDED_ERROR
    assert (
        relay_call_rejection(
            "unifi_execute",
            {"tool": "unifi_get_support_bundle", "arguments": {"probe": "summary"}},
        )
        == RELAY_EXCLUDED_ERROR
    )
    assert (
        relay_call_rejection(
            "protect_batch",
            {
                "operations": [
                    {"tool": "protect_list_cameras", "arguments": {}},
                    {"tool": "protect_get_support_bundle", "arguments": {}},
                ]
            },
        )
        == RELAY_EXCLUDED_ERROR
    )
    assert relay_call_rejection("unifi_tool_index", {"include_schemas": True}) is None
    assert relay_call_rejection("unifi_batch", {"operations": [{"tool": "unifi_list_devices"}]}) is None


def test_nested_meta_tool_composition_is_rejected_while_direct_meta_calls_remain_available():
    nested_calls = [
        (
            "unifi_execute",
            {
                "tool": "unifi_execute",
                "arguments": {"tool": "unifi_get_support_bundle", "arguments": {"probe": "summary"}},
            },
        ),
        (
            "unifi_execute",
            {
                "tool": "unifi_batch",
                "arguments": {"operations": [{"tool": "unifi_get_support_bundle", "arguments": {}}]},
            },
        ),
        (
            "unifi_batch",
            {
                "operations": [
                    {
                        "tool": "unifi_execute",
                        "arguments": {"tool": "unifi_get_support_bundle", "arguments": {}},
                    }
                ]
            },
        ),
        ("unifi_execute", {"tool": "unifi_tool_index", "arguments": {"include_schemas": True}}),
        ("unifi_batch", {"operations": [{"tool": "unifi_batch_status", "arguments": {"jobId": "job"}}]}),
        # A wrapped cancel would skip the relay's job scoping, whatever the shared package knows.
        ("unifi_execute", {"tool": "unifi_batch_cancel", "arguments": {"jobId": "job"}}),
        ("protect_batch", {"operations": [{"tool": "protect_batch_cancel", "arguments": {"jobIds": ["job"]}}]}),
    ]

    for tool_name, arguments in nested_calls:
        assert relay_call_rejection(tool_name, arguments) == RELAY_NESTED_META_ERROR

    assert relay_call_rejection("unifi_tool_index", {}) is None
    assert relay_call_rejection("unifi_batch_status", {"jobId": "job"}) is None


@pytest.mark.parametrize("wrapper", ["protect_read", "protect_change", "protect_disrupt"])
def test_the_effect_dispatchers_run_domain_tools_only(wrapper):
    assert relay_call_rejection(wrapper, {"tool": "protect_list_cameras"}) is None
    assert relay_call_rejection(wrapper, {"tool": "protect_get_support_bundle"}) == RELAY_EXCLUDED_ERROR
    for nested in ("protect_execute", "protect_disrupt", "protect_batch", "protect_batch_cancel"):
        inner = {"tool": nested, "arguments": {"tool": "protect_reboot_camera"}}
        assert relay_call_rejection(wrapper, inner) == RELAY_NESTED_META_ERROR


def test_every_read_in_a_list_is_checked():
    allowed = {"calls": [{"tool": "protect_list_cameras"}, {"tool": "protect_list_lights"}]}
    assert relay_call_rejection("protect_read", allowed) is None
    allowed["calls"].append({"tool": "protect_get_support_bundle"})
    assert relay_call_rejection("protect_read", allowed) == RELAY_EXCLUDED_ERROR
