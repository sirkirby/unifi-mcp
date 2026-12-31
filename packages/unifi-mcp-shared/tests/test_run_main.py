"""The entry point every server shares."""

import logging

from unifi_core import sign_ins
from unifi_mcp_shared.server_lifecycle import run_main


def test_a_server_counts_its_sign_ins_with_the_others(monkeypatch, tmp_path):
    monkeypatch.setenv(sign_ins.RECORD_VARIABLE, str(tmp_path / "sign-ins.db"))
    seen = []

    async def main():
        for _ in range(sign_ins.PER_MINUTE):
            seen.append(sign_ins._sign_ins.wait("console", take=True) == 0)

    run_main(main, logger=logging.getLogger("test"))
    assert seen == [True] * 4 + [False], "one is left for a person"
    assert sign_ins.SignIns(tmp_path / "sign-ins.db").wait("console", take=False) > 0
