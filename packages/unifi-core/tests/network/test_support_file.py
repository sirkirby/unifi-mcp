"""Synthetic UniFi OS support files. No controller or local logs needed."""

import gzip
import io
import tarfile

import pytest
from unifi_core.exceptions import UniFiValidationError
from unifi_core.network import support_file as support

KERNEL = "support-test/system/var/log/kern.log"
JOURNAL = "support-test/system/systemd/journalctl-all"
RESET = b"al_eth eth2: al_mod_eth_reset_task restarting interface\n"
WATCHDOG = b"NETDEV WATCHDOG: eth2 (al_eth): transmit queue 0 timed out\n"
BOOT = b"-- Boot 0123456789abcdef0123456789abcdef --\n"


def archive(tmp_path, files):
    path = tmp_path / "private-name.tgz"
    with tarfile.open(path, "w:gz") as tar:
        for name, content in files:
            info = tarfile.TarInfo(name)
            if content is None:
                info.type = tarfile.SYMTYPE
                info.linkname = "ignored"
                tar.addfile(info)
            else:
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))
    return str(path)


def test_previous_boot_spans_rotations_without_counting_other_sources_twice(tmp_path):
    kernel = b"2026-01-01T02:00:00+02:00 private-host kernel: "
    journal = b"2026-01-01T02:00:00+0200 kernel: "
    path = archive(
        tmp_path,
        [
            (
                KERNEL,
                b"2026-01-01T00:02:00Z private-host kernel: Linux version test\n"
                b"2026-01-01T00:02:01Z private-host kernel: " + RESET,
            ),
            (KERNEL + ".2.zst", support.zstd.compress(kernel + WATCHDOG + kernel + RESET)),
            (
                KERNEL + ".1.gz",
                gzip.compress(
                    kernel
                    + RESET
                    + kernel
                    + b"eth2: free uncompleted tx skb qid 0\n"
                    + kernel
                    + b"eth2: al_mod_eth_lm_mode_change link down\n"
                ),
            ),
            (
                JOURNAL,
                journal
                + WATCHDOG
                + journal
                + RESET
                + b"2026-01-01T00:00:01Z systemd-networkd[123]: eth2: Lost carrier\n"
                + b"2026-01-01T00:00:02Z systemd-networkd[123]: eth2: Gained carrier\n"
                + BOOT
                + b"2026-01-01T00:02:00Z kernel: "
                + RESET,
            ),
        ],
    )
    summary = support.summarize_support_file(path, "eth2", "previous")
    kernel_log = summary["sources"]["kernel"]
    assert kernel_log["retained_from"] == "2026-01-01T00:00:00+00:00"
    assert kernel_log["retained_to"] == "2026-01-01T00:02:01+00:00"
    assert kernel_log["counts"] == {
        "transmit_timeouts": 1,
        "driver_resets": 2,
        "carrier_lost": 0,
        "carrier_gained": 0,
        "uncompleted_tx": 1,
        "link_down": 1,
    }
    journal_log = summary["sources"]["journal"]
    assert journal_log["counts"] == {
        "transmit_timeouts": 1,
        "driver_resets": 1,
        "carrier_lost": 1,
        "carrier_gained": 1,
        "uncompleted_tx": 0,
        "link_down": 0,
    }
    assert journal_log["selected_to"] == "2026-01-01T00:00:02+00:00"
    assert "private" not in repr(summary)
    assert "0123456789abcdef" not in repr(summary)
    assert "WATCHDOG" not in repr(summary)
    latest = support.summarize_support_file(path, "eth2", "latest")["sources"]
    assert latest["kernel"]["counts"]["driver_resets"] == 1
    assert latest["journal"]["counts"]["transmit_timeouts"] == 0
    assert support.summarize_support_file(path, "eth2")["sources"]["kernel"]["counts"]["driver_resets"] == 3


def test_kernel_boot_selection_with_uptime_prefixes(tmp_path):
    log = (
        b"2026-01-01T00:00:00Z host kernel: [    0.000000] Linux version test\n"
        b"2026-01-01T00:00:01Z host kernel: [    1.000000] "
        + WATCHDOG
        + b"2026-01-01T00:00:02Z host kernel: [    2.000000] reported Linux version test\n"
        + b"2026-01-01T00:02:00Z host kernel: [0.000000] Linux version test\n"
        + b"2026-01-01T00:02:01Z host kernel: [    1.000000] "
        + RESET
    )
    path = archive(tmp_path, [(KERNEL, log)])
    previous = support.summarize_support_file(path, "eth2", "previous")["sources"]["kernel"]
    latest = support.summarize_support_file(path, "eth2", "latest")["sources"]["kernel"]
    assert previous["boot_boundary_observed"] is True
    assert previous["selected_from"] == "2026-01-01T00:00:00+00:00"
    assert previous["selected_to"] == "2026-01-01T00:00:02+00:00"
    assert previous["retained_to"] == "2026-01-01T00:02:01+00:00"
    assert previous["counts"]["transmit_timeouts"] == 1
    assert previous["counts"]["driver_resets"] == 0
    assert latest["retained_from"] == "2026-01-01T00:00:00+00:00"
    assert latest["selected_from"] == "2026-01-01T00:02:00+00:00"
    assert latest["counts"]["transmit_timeouts"] == 0
    assert latest["counts"]["driver_resets"] == 1


def test_exact_interface_half_open_window_and_missing_boot(tmp_path):
    prefix = b"2026-01-01T00:00:01Z kernel: "
    path = archive(
        tmp_path,
        [
            ("../" + JOURNAL, prefix + RESET),
            ("support-test/system/var/log/messages", prefix + RESET),
            (
                JOURNAL,
                b"2025-12-31T23:59:59Z kernel: "
                + RESET
                + prefix
                + RESET
                + prefix
                + RESET.replace(b"eth2", b"eth20")
                + prefix
                + RESET.replace(b"eth2", b"eth2.1")
                + prefix
                + RESET.replace(b"eth2", b"veth2")
                + b"2026-01-01T00:00:01Z unrelated: "
                + RESET
                + b"2026-01-01T00:00:02Z kernel: "
                + RESET,
            ),
        ],
    )
    sources = support.summarize_support_file(
        path,
        "eth2",
        start="2026-01-01T01:00:01+01:00",
        end="2026-01-01T00:00:02Z",
    )["sources"]
    assert sources["journal"]["counts"]["driver_resets"] == 1
    assert sources["journal"]["retained_from"] == "2025-12-31T23:59:59+00:00"
    assert sources["kernel"]["counts"] is None
    assert support.summarize_support_file(path, "eth2", "previous")["sources"]["journal"]["counts"] is None
    assert not (tmp_path / "support-test").exists()


@pytest.mark.parametrize(
    "fields",
    [
        {"interface": "eth.*"},
        {"interface": "eth2\n"},
        {"boot": "other"},
        {"start": "2026-01-01"},
        {"end": "invalid"},
        {"start": "2026-01-02T00:00:00Z", "end": "2026-01-01T00:00:00Z"},
    ],
)
def test_invalid_selection_fails_before_opening_archive(tmp_path, fields):
    options = {"interface": "eth2", **fields}
    with pytest.raises(UniFiValidationError, match="interface|ISO 8601|precede"):
        support.summarize_support_file(str(tmp_path / "private-name.tgz"), **options)


@pytest.mark.parametrize("files", [[(JOURNAL, None)], [(KERNEL, b""), (KERNEL, b"")], [(KERNEL + ".1.gz", b"invalid")]])
def test_malformed_members_do_not_echo_paths(tmp_path, files):
    with pytest.raises(UniFiValidationError) as error:
        support.summarize_support_file(archive(tmp_path, files), "eth2")
    assert "private-name" not in str(error.value)


def test_symlink_relative_path_and_bad_archive_are_refused(tmp_path):
    bad = tmp_path / "private-name.tgz"
    bad.write_bytes(b"not gzip")
    link = tmp_path / "link.tgz"
    link.symlink_to(bad)
    for path in (bad, link, bad.name, tmp_path / "missing.tgz"):
        with pytest.raises(UniFiValidationError) as error:
            support.summarize_support_file(str(path), "eth2")
        assert str(path) not in str(error.value)


@pytest.mark.parametrize("limit", ["_MAX_ARCHIVE", "_MAX_UNPACKED", "_MAX_LOGS", "_MAX_LINE", "_MAX_MEMBERS"])
def test_scan_limits_fail_closed(tmp_path, monkeypatch, limit):
    path = archive(tmp_path, [(KERNEL, RESET), (KERNEL + ".1.zst", support.zstd.compress(RESET))])
    monkeypatch.setattr(support, limit, 1)
    with pytest.raises(UniFiValidationError):
        support.summarize_support_file(path, "eth2")


def test_a_window_outside_retention_does_not_report_zero_faults(tmp_path):
    path = archive(tmp_path, [(JOURNAL, b"2026-01-01T00:00:00Z kernel: " + RESET)])
    result = support.summarize_support_file(path, "eth2", end="2025-12-31T00:00:00Z")
    assert result["sources"]["journal"]["retained_to"] == "2026-01-01T00:00:00+00:00"
    assert result["sources"]["journal"]["counts"] is None
