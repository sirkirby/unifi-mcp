"""Every innerspace tool with a risk class enforces it through the real permission decorator.

The tests come from testsupport/risk_class_enforcement.py and walk this app's
manifest, so they cover a reachability or erases_data tool as soon as one is
generated into it.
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

from unifi_innerspace_mcp.categories import INNERSPACE_CATEGORY_MAP

RISK_APP = RiskApp(
    src=Path(__file__).resolve().parents[2] / "src" / "unifi_innerspace_mcp",
    server_prefix="innerspace",
    category_map=INNERSPACE_CATEGORY_MAP,
)
