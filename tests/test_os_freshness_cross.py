# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The OS freshness audit's cross-build check (scripts/os_freshness_cross.py):
a FreeBSD or NetBSD release upstream that installer/cross/targets does not
build on is an error.  Offline: saved endoflife.date answers only."""

import datetime
import shutil
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO / "scripts"))

# pylint: disable=wrong-import-position,import-error
import os_freshness_cross as cross  # noqa: E402
from os_freshness_core import ERROR, Lifecycle, Report  # noqa: E402

TODAY = datetime.date(2026, 12, 15)
FREEBSD = {
    "name": "FreeBSD",
    "rule": "newest_point_per_major",
    "cycle_pattern": r"^\d+\.\d+$",
}
NETBSD = {"name": "NetBSD", "rule": "all_supported"}
# endoflife.date as of 2026-12-15 (cycles trimmed).
FREEBSD_CYCLES = [
    {"cycle": "14.5", "releaseDate": "2026-09-08", "eol": "2027-06-30"},
    {"cycle": "15.1", "releaseDate": "2026-06-16", "eol": "2027-03-31"},
    {"cycle": "14.4", "releaseDate": "2026-03-10", "eol": "2026-12-31"},
    {"cycle": "15", "releaseDate": "2025-12-02", "eol": "2029-12-31"},
]
NETBSD_CYCLES = [
    {"cycle": "11", "releaseDate": "2026-07-30", "eol": False},
    {"cycle": "10", "releaseDate": "2024-03-28", "eol": False},
    {"cycle": "9", "releaseDate": "2020-02-14", "eol": "2026-08-31"},
]


@pytest.fixture(name="repo")
def _repo(tmp_path):
    table = tmp_path / cross.CROSS_TABLE
    table.parent.mkdir(parents=True)
    shutil.copy(_REPO / cross.CROSS_TABLE, table)
    return tmp_path


def _check(repo, freebsd=None, netbsd=None):
    lifecycles = {
        "freebsd": Lifecycle("freebsd", FREEBSD, freebsd or FREEBSD_CYCLES, TODAY),
        "netbsd": Lifecycle("netbsd", NETBSD, netbsd or NETBSD_CYCLES, TODAY),
    }
    report = Report()
    cross.check_cross_targets(lifecycles, repo, report)
    return report


def test_the_table_reads_by_os_and_major():
    legs = cross.cross_targets(_REPO)
    assert legs[("freebsd", "14")]["releases"] == {"14.5"}
    assert sorted(legs[("freebsd", "15")]["archs"]) == [
        "aarch64",
        "powerpc64le",
        "riscv64",
    ]
    assert legs[("netbsd", "11")]["name"] == "netbsd11"


def test_todays_releases_are_all_built(repo):
    # NetBSD 10.2 / 11.1 exist, but NetBSD is compared by major.
    assert _check(repo).findings == []


def test_a_newer_freebsd_point_release_is_flagged(repo):
    newer = [{"cycle": "14.6", "releaseDate": "2026-12-01", "eol": "2027-12-31"}]
    report = _check(repo, freebsd=newer + FREEBSD_CYCLES)
    assert report.count(ERROR) == 1
    finding = report.findings[0]
    assert finding.title == (
        "FreeBSD 14.6 is out but the cross-built freebsd14 legs build on 14.5"
    )
    assert any("make sync-cross-tooling" in step for step in finding.steps)


def test_a_new_major_without_legs_is_flagged(repo):
    newer = [
        {"cycle": "15.2", "releaseDate": "2026-12-01", "eol": "2027-09-30"},
        {"cycle": "16.0", "releaseDate": "2026-12-10", "eol": "2027-12-31"},
    ]
    report = _check(repo, freebsd=newer + FREEBSD_CYCLES)
    titles = sorted(f.title for f in report.findings)
    assert titles == [
        "FreeBSD 15.2 is out but the cross-built freebsd15 legs build on 15.1",
        "FreeBSD 16.0 is supported but no cross-built leg builds on it",
    ]
    major = next(f for f in report.findings if "16.0" in f.title)
    assert "aarch64, powerpc64le, riscv64" in major.what


def test_a_new_netbsd_major_is_flagged(repo):
    newer = [{"cycle": "12", "releaseDate": "2026-12-01", "eol": False}]
    report = _check(repo, netbsd=newer + NETBSD_CYCLES)
    assert [f.title for f in report.findings] == [
        "NetBSD 12 is supported but no cross-built leg builds on it"
    ]


def test_not_yet_released_and_past_eol_are_ignored(repo):
    future = [{"cycle": "14.6", "releaseDate": "2027-03-01", "eol": "2028-01-31"}]
    assert _check(repo, freebsd=future + FREEBSD_CYCLES).findings == []


def test_no_table_no_check(tmp_path):
    report = Report()
    cross.check_cross_targets({}, tmp_path, report)
    assert cross.cross_targets(tmp_path) is None and report.findings == []
