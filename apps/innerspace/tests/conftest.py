"""Pytest configuration for unifi-innerspace-mcp tests."""

import sys
from pathlib import Path

# Scrub inherited settings and block outbound network access before anything
# imports the app; see testsupport/unifi_test_guard.py.
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "testsupport"))
import unifi_test_guard  # noqa: E402

unifi_test_guard.protect_test_session()

from unifi_test_guard import fail_on_outbound_network_access, own_sign_ins, pytest_configure  # noqa: E402,F401

stub_automatic_controller_connects = unifi_test_guard.connect_stub("unifi_innerspace_mcp.runtime")

# Add the app's src directory to path so unifi_innerspace_mcp is importable
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).parent))

from innerspace_stub import connected, console, manager  # noqa: E402,F401  (fixtures, by name)

# Import every tool module before any test can import main, so tool tests get the
# undecorated body whatever the order; see testsupport/tool_module_isolation.py.
from tool_module_isolation import preload_tool_modules  # noqa: E402

preload_tool_modules("unifi_innerspace_mcp")
