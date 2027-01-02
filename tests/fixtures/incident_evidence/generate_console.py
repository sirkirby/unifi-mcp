"""Generate console-labelling fixtures using the Python reference.

Run with ``uv run --package unifi-core python
 tests/fixtures/incident_evidence/generate_console.py [--check]``.
The check mode also runs in ``tests/test_incident_console_fixtures.py``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from generate_combine import failure, load, split
from unifi_core.incident_collection import combine_incident_evidence, evidence_from_console
from unifi_core.incident_evidence import evidence_to_json

ROOT = Path(__file__).resolve().parent


def fixtures():
    full = load("network_protect_real_shapes")
    network, protect = split(full, "network"), split(full, "protect")
    labelled = {
        "products": (full, "home"),
        "conflicting_versions": (load("conflicting_versions"), "lake"),
        "summary_free_identity": (load("tool_response_envelopes"), "barn"),
        "mapping_outcomes": (load("mapping_outcomes"), "office"),
        "failed_source": (failure(network, "timeout"), "branch-2"),
    }
    combined = {
        # The same product read on two consoles: one source ID each, so the sets combine.
        "same_product_on_two_consoles": [(network, "home"), (network, "lake")],
        "products_on_two_consoles": [
            (network, "home"),
            (protect, "home"),
            (network, "lake"),
            (failure(protect, "unsupported", "protect"), "lake"),
        ],
    }
    refused = {
        "not_a_handle": (network, "Home"),
        "reserved_handle": (network, "all"),
        "fan_out_marker": (network, "*"),
        "already_labelled": (evidence_from_console(network, "home"), "lake"),
    }
    result = {}
    for name, (document, console) in labelled.items():
        value = {
            "input": evidence_to_json(document),
            "console": console,
            "expected": evidence_to_json(evidence_from_console(document, console)),
        }
        result[f"label_{name}"] = value
    for name, pairs in combined.items():
        value = {
            "inputs": [evidence_to_json(document) for document, _ in pairs],
            "consoles": [console for _, console in pairs],
            "expected": evidence_to_json(combine_incident_evidence([evidence_from_console(d, c) for d, c in pairs])),
        }
        result[f"combine_{name}"] = value
    for name, (document, console) in refused.items():
        try:
            evidence_from_console(document, console)
        except ValueError:
            result[f"refuse_{name}"] = {"input": evidence_to_json(document), "console": console, "error": True}
        else:
            raise AssertionError(f"{name} was not refused")
    return {
        name: json.dumps(value, sort_keys=True, indent=2, ensure_ascii=True) + "\n" for name, value in result.items()
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Fail if fixtures differ from Python reference")
    args = parser.parse_args()
    target = ROOT / "console"
    values = fixtures()
    if args.check:
        stale = [
            name
            for name, content in values.items()
            if not (target / f"{name}.json").exists() or (target / f"{name}.json").read_text() != content
        ]
        stale.extend(path.stem for path in target.glob("*.json") if path.stem not in values)
        if stale:
            parser.exit(1, f"Console fixtures drifted: {', '.join(stale)}\n")
        print(f"{len(values)} console fixtures match Python reference")
    else:
        target.mkdir(exist_ok=True)
        for name, content in values.items():
            (target / f"{name}.json").write_text(content)


if __name__ == "__main__":
    main()
