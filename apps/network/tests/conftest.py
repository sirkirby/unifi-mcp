"""Pytest configuration for unifi-network-mcp tests."""

import sys
from pathlib import Path

# Scrub inherited controller settings and block outbound network access before
# anything imports the code under test; see testsupport/unifi_test_guard.py.
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "testsupport"))
import unifi_test_guard  # noqa: E402

unifi_test_guard.protect_test_session()

from unifi_test_guard import fail_on_outbound_network_access, pytest_configure  # noqa: E402,F401

stub_automatic_controller_connects = unifi_test_guard.connect_stub("unifi_network_mcp.runtime")

# Add the network app's src directory to path so unifi_network_mcp is importable
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))


# Tool tests call the tool bodies directly. Which body a test gets depends on the
# ``server.tool`` decorator in force when the tool module is first imported: the
# import-time placeholder returns the undecorated body, while importing
# ``unifi_network_mcp.main`` installs ``permissioned_tool`` for the rest of the
# process, so a module first imported after that is wrapped (policy gate, preview
# token, risk class). Left alone, the outcome depended on test order and on how
# pytest-xdist split the files. Import every tool module now, before any test
# module can import ``main``, so every tool test sees the undecorated body.
# Enforcement through the real decorator is tested explicitly in
# tests/unit/test_risk_class_enforcement.py, never by riding import order.
import importlib  # noqa: E402
import pkgutil  # noqa: E402

import unifi_network_mcp.tools as _network_tools  # noqa: E402

for _module in pkgutil.iter_modules(_network_tools.__path__):
    importlib.import_module(f"{_network_tools.__name__}.{_module.name}")
