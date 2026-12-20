"""Tests for shared Site Manager validation helpers and the models/managers boundary."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest
import unifi_core
from unifi_core.exceptions import UniFiValidationError


def _models_dir() -> Path:
    return Path(unifi_core.__file__).resolve().parent / "sitemanager" / "models"


def _manager_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "unifi_core.sitemanager.managers" or alias.name.startswith(
                    "unifi_core.sitemanager.managers."
                ):
                    found.append(f"{path.name}:{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            is_abs_manager = module == "unifi_core.sitemanager.managers" or module.startswith(
                "unifi_core.sitemanager.managers."
            )
            is_rel_manager = node.level > 0 and (module == "managers" or module.startswith("managers."))
            if is_abs_manager or is_rel_manager:
                prefix = "." * node.level
                found.append(f"{path.name}:{node.lineno}: from {prefix}{module} import ...")
    return found


def test_models_do_not_import_managers():
    models_dir = _models_dir()
    files = sorted(models_dir.glob("*.py"))
    assert files, f"No model files found in {models_dir}"
    offenders = [entry for path in files for entry in _manager_imports(path)]
    assert offenders == [], "sitemanager/models must not import sitemanager/managers:\n" + "\n".join(offenders)


def test_models_validate_without_loading_managers():
    script = """
import sys
from unifi_core.sitemanager.models.isp_metrics import (
    SiteManagerMetricsGetInput,
    SiteManagerMetricsQueryInput,
    SiteManagerMetricsSiteInput,
)
from unifi_core.sitemanager.models.reads import (
    SiteManagerConfigInput,
    SiteManagerDevicesInput,
    SiteManagerHostInput,
    SiteManagerPageInput,
)

SiteManagerMetricsSiteInput(host_id="host-1", site_id="site-1", begin_timestamp="2026-01-01T00:00:00Z")
SiteManagerMetricsGetInput(metric_type="5m", duration="24h")
SiteManagerMetricsGetInput(begin_timestamp="2026-01-01T00:00:00Z", end_timestamp="2026-01-02T00:00:00Z")
SiteManagerMetricsQueryInput(sites=[{"host_id": "host-1", "site_id": "site-1"}])
SiteManagerPageInput(page_size=10, cursor="tok")
SiteManagerDevicesInput(host_ids=["host-1"], updated_since="2026-01-01T00:00:00Z")
SiteManagerHostInput(host_id="host:1")
SiteManagerConfigInput(config_id="cfg-1")

loaded = sorted(
    name for name in sys.modules
    if name == "unifi_core.sitemanager.managers" or name.startswith("unifi_core.sitemanager.managers.")
)
assert not loaded, f"manager modules loaded: {loaded}"
"""
    src_root = str(Path(unifi_core.__file__).resolve().parent.parent)
    env = dict(os.environ)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_root}{os.pathsep}{existing}" if existing else src_root
    result = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr or result.stdout


@pytest.mark.parametrize("value", ["2026-01-31T00:00:00Z", "2026-01-31T03:00:00+03:00"])
def test_rfc3339_accepts_offset_timestamps(value):
    from unifi_core.sitemanager import validation

    assert validation.rfc3339(value, "updated_since") == value


@pytest.mark.parametrize("value", ["", "2026-01-31", "2026-01-31T00:00:00", "not-a-time", None, 123])
def test_rfc3339_rejects_invalid_values(value):
    from unifi_core.sitemanager import validation

    with pytest.raises(UniFiValidationError, match="updated_since must be an RFC 3339 timestamp"):
        validation.rfc3339(value, "updated_since")


def test_durations_mapping():
    from unifi_core.sitemanager import validation

    assert validation.DURATIONS == {"5m": ("24h",), "1h": ("7d", "30d")}


def test_page_params_builds_query_and_rejects_invalid_values():
    from unifi_core.sitemanager import validation

    assert validation.page_params(None, None) == []
    assert validation.page_params(500, "cursor-1") == [("pageSize", "500"), ("nextToken", "cursor-1")]
    for bad_size in (True, False, 0, 501, "10"):
        with pytest.raises(UniFiValidationError, match="page_size must be between 1 and 500"):
            validation.page_params(bad_size, None)
    for bad_token in ("", "   ", 7):
        with pytest.raises(UniFiValidationError, match="next_token"):
            validation.page_params(None, bad_token)


def test_path_segment_encodes_and_rejects_unsafe_values():
    from unifi_core.sitemanager import validation

    assert validation.path_segment("900A6F00:123", "host") == "900A6F00%3A123"
    for bad in ("", ".", "..", "a/b", "a%2Fb", "a b", "x" * 257, None):
        with pytest.raises(UniFiValidationError, match="Invalid host id"):
            validation.path_segment(bad, "host")


def test_manager_reexports_preserve_backwards_compatibility():
    from unifi_core.sitemanager import validation
    from unifi_core.sitemanager.managers import connection_manager, inventory_manager, isp_metrics_manager

    assert connection_manager.path_segment is validation.path_segment
    assert inventory_manager.MAX_PAGE_SIZE == validation.MAX_PAGE_SIZE
    assert inventory_manager.page_params is validation.page_params
    assert inventory_manager.rfc3339 is validation.rfc3339
    assert isp_metrics_manager.DURATIONS is validation.DURATIONS
