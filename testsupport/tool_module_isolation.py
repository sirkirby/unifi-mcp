"""Keep the tool functions a test imports independent of test order.

A tool module's functions are whatever the app's ``server.tool`` decorator
returned when the module was first imported in the process:

- before ``unifi_<app>_mcp.main`` is imported, the import-time placeholder
  returns the undecorated body;
- once ``main`` is imported, ``permissioned_tool`` is installed for the rest of
  the process, and a module imported after that gets the gated wrapper (policy
  gate, preview token, risk class).

Tool tests call the bodies directly, so without care the function they get
depends on which test imported ``main`` first and on how pytest-xdist splits
the files. Each app's conftest calls ``preload_tool_modules`` so every tool
test sees the undecorated body; enforcement through the real decorator is
tested on purpose in each app's ``test_risk_class_enforcement.py``.
"""

from __future__ import annotations

import importlib
import pkgutil
import sys
from types import ModuleType


def preload_tool_modules(package: str) -> None:
    """Import every module of ``<package>.tools`` now, under the import-time placeholder."""
    tools = importlib.import_module(f"{package}.tools")
    for module in pkgutil.iter_modules(tools.__path__):
        importlib.import_module(f"{tools.__name__}.{module.name}")


def drop_package_modules(package: str) -> dict[str, ModuleType]:
    """Remove ``package``'s submodules from ``sys.modules`` and return them for ``restore_package_modules``."""
    prefix = f"{package}."
    removed = {name: module for name, module in sys.modules.items() if name.startswith(prefix)}
    for name in removed:
        del sys.modules[name]
    return removed


def restore_package_modules(package: str, saved: dict[str, ModuleType]) -> None:
    """Drop the copies a test re-imported and put back *saved*, parent attributes included.

    Importing a submodule also binds it as an attribute of its parent package, so
    restoring ``sys.modules`` alone would leave ``<package>.main`` and friends
    pointing at the re-imported copies.
    """
    drop_package_modules(package)
    sys.modules.update(saved)
    for name, module in saved.items():
        parent, _, child = name.rpartition(".")
        if parent in sys.modules:
            setattr(sys.modules[parent], child, module)
