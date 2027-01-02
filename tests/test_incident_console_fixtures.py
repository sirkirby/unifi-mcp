"""The console-labelling fixtures the worker compares against are Core's own output."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from unifi_core.incident_collection import combine_incident_evidence, evidence_from_console
from unifi_core.incident_evidence import canonical_json

CORPUS = Path(__file__).resolve().parent / "fixtures/incident_evidence"


def test_console_fixture_drift() -> None:
    subprocess.run([sys.executable, str(CORPUS / "generate_console.py"), "--check"], check=True)


@pytest.mark.parametrize("path", sorted((CORPUS / "console").glob("*.json")), ids=lambda p: p.stem)
def test_console_corpus(path: Path) -> None:
    fixture = json.loads(path.read_text())
    if fixture.get("error"):
        with pytest.raises(ValueError):
            evidence_from_console(fixture["input"], fixture["console"])
    elif "inputs" in fixture:
        labelled = [evidence_from_console(doc, console) for doc, console in zip(fixture["inputs"], fixture["consoles"])]
        assert canonical_json(combine_incident_evidence(labelled)) == canonical_json(fixture["expected"])
    else:
        assert canonical_json(evidence_from_console(fixture["input"], fixture["console"])) == canonical_json(
            fixture["expected"]
        )
