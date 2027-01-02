"""The Python rules pass every case in the published targeting contract."""

from __future__ import annotations

import json
import re

import pytest
from unifi_core.policy_gate import RISK_CLASSES
from unifi_core.targeting import (
    CONSOLE_HANDLE_PATTERN,
    FAN_OUT,
    PREVIEW_REFUSAL_CODE,
    RESERVED_CONSOLE_HANDLES,
    RESOURCE_CONSOLE_SEGMENT,
    TARGETING_CONTRACT_VERSION,
    ConsoleConfigurationError,
    ConsoleIdentity,
    ConsoleProfile,
    ConsoleRegistry,
    TargetRefused,
    console_resource_uri,
    is_console_handle,
    load_targeting_contract,
    operation_for,
    resolve_resource_target,
    resolve_targets,
    resource_uris_from_console,
)
from unifi_core.targeting.rules import RefusalCode

CONTRACT = load_targeting_contract()


def _registry(consoles):
    """Build a registry the way setup would: each console gets its own host and identity."""
    return ConsoleRegistry(
        ConsoleProfile(
            console=entry["console"],
            host=f"10.0.0.{index + 1}",
            identity=ConsoleIdentity(kind="mac", value=f"02:00:00:00:00:{index + 1:02x}"),
            default_site=entry["default_site"],
        )
        for index, entry in enumerate(consoles)
    )


def test_contract_identifies_itself():
    assert CONTRACT["contract"] == "unifi-console-targeting"
    assert CONTRACT["version"] == TARGETING_CONTRACT_VERSION


def test_contract_constants_match_the_rules():
    assert CONTRACT["fan_out"] == FAN_OUT
    assert CONTRACT["handle_pattern"] == CONSOLE_HANDLE_PATTERN
    assert set(CONTRACT["reserved_handles"]) == RESERVED_CONSOLE_HANDLES
    assert set(CONTRACT["refusal_codes"]) == set(RefusalCode.__args__)
    assert CONTRACT["preview_refusal_code"] == PREVIEW_REFUSAL_CODE
    assert CONTRACT["resource_console_segment"] == RESOURCE_CONSOLE_SEGMENT


def test_every_configuration_code_is_exercised():
    seen = {case["expect"]["refused"] for case in CONTRACT["registry_cases"] if "refused" in case["expect"]}
    assert seen == set(CONTRACT["configuration_codes"])


_ENDPOINTS = {"a": "10.0.0.1", "b": "10.0.0.2"}


@pytest.mark.parametrize("case", CONTRACT["registry_cases"], ids=lambda case: case["name"])
def test_registry_case(case):
    profiles = [
        ConsoleProfile(
            console=entry["console"],
            host=_ENDPOINTS[entry["endpoint"]],
            identity=None if entry["identity"] is None else ConsoleIdentity.parse(entry["identity"]),
        )
        for entry in case["consoles"]
    ]
    if "refused" in case["expect"]:
        with pytest.raises(ConsoleConfigurationError) as refused:
            ConsoleRegistry(profiles)
        assert refused.value.code == case["expect"]["refused"]
    else:
        assert ConsoleRegistry(profiles).mode == case["expect"]["mode"]


def test_every_refusal_code_is_exercised():
    seen = {
        case["expect"]["refused"]
        for case in CONTRACT["operation_cases"] + CONTRACT["targeting_cases"]
        if isinstance(case["expect"], dict) and "refused" in case["expect"]
    }
    assert seen == set(CONTRACT["refusal_codes"])


def test_every_risk_class_is_exercised():
    seen = {
        case["risk"]
        for case in CONTRACT["operation_cases"]
        if isinstance(case["risk"], str) and case["risk"] in RISK_CLASSES
    }
    assert seen == set(RISK_CLASSES)


@pytest.mark.parametrize("case", CONTRACT["handle_cases"], ids=lambda case: repr(case["value"]))
def test_handle_case(case):
    assert is_console_handle(case["value"]) is case["valid"]
    # The pattern alone is what other runtimes implement; reserved words are a separate list.
    pattern_match = re.fullmatch(CONTRACT["handle_pattern"], case["value"]) is not None
    assert (pattern_match and case["value"] not in CONTRACT["reserved_handles"]) is case["valid"]


@pytest.mark.parametrize(
    "case", CONTRACT["operation_cases"], ids=lambda case: f"{case['permission_action']}/{case['risk']}"
)
def test_operation_case(case):
    expect = case["expect"]
    if isinstance(expect, dict):
        with pytest.raises(TargetRefused) as refused:
            operation_for(case["permission_action"], case["risk"])
        assert refused.value.code == expect["refused"]
    else:
        assert operation_for(case["permission_action"], case["risk"]) == expect


@pytest.mark.parametrize("case", CONTRACT["targeting_cases"], ids=lambda case: case["name"])
def test_targeting_case(case):
    registry = _registry(case["consoles"])
    request = case["request"]
    if "refused" in case["expect"]:
        with pytest.raises(TargetRefused) as refused:
            resolve_targets(registry, request["console"], operation=request["operation"], site=request["site"])
        assert refused.value.code == case["expect"]["refused"]
    else:
        targets = resolve_targets(registry, request["console"], operation=request["operation"], site=request["site"])
        assert [[target.console, target.site] for target in targets] == case["expect"]["targets"]
        if request["operation"] == "write":
            assert len(targets) == 1


@pytest.mark.parametrize("case", CONTRACT["identity_cases"], ids=lambda case: case["token"])
def test_identity_case(case):
    if case["canonical"] is None:
        with pytest.raises(ValueError):
            ConsoleIdentity.parse(case["token"])
    else:
        assert ConsoleIdentity.parse(case["token"]).token == case["canonical"]


def test_case_names_are_unique():
    names = [case["name"] for case in CONTRACT["targeting_cases"] + CONTRACT["registry_cases"]]
    assert len(names) == len(set(names))


@pytest.mark.parametrize(
    "case", CONTRACT["resource_uri_cases"], ids=lambda case: f"{case['uri']!r}+{case['console']!r}"
)
def test_resource_uri_case(case):
    if case["expect"] is None:
        with pytest.raises(ValueError):
            console_resource_uri(case["uri"], case["console"])
    else:
        assert console_resource_uri(case["uri"], case["console"]) == case["expect"]


@pytest.mark.parametrize("case", CONTRACT["resource_label_cases"], ids=lambda case: case["name"])
def test_resource_label_case(case):
    if case["expect"] is None:
        with pytest.raises(ValueError):
            resource_uris_from_console(case["value"], case["console"], case["resources"])
    else:
        before = json.dumps(case["value"])
        assert resource_uris_from_console(case["value"], case["console"], case["resources"]) == case["expect"]
        assert json.dumps(case["value"]) == before


@pytest.mark.parametrize("case", CONTRACT["resource_cases"], ids=lambda case: case["name"])
def test_resource_case(case):
    registry = _registry(case["consoles"])
    expect = case["expect"]
    if "refused" in expect:
        with pytest.raises(TargetRefused) as refused:
            resolve_resource_target(registry, case["uri"])
        assert refused.value.code == expect["refused"]
    else:
        target, uri = resolve_resource_target(registry, case["uri"])
        assert [target.console, target.site] == expect["target"]
        assert uri == expect["uri"]


def test_every_resource_refusal_but_writes_and_classification_is_exercised():
    seen = {case["expect"]["refused"] for case in CONTRACT["resource_cases"] if "refused" in case["expect"]}
    assert seen == set(CONTRACT["refusal_codes"]) - {"fan_out_write", "unclassified_tool"}
