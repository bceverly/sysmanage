# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The advisor's ``fix_kind`` (2026-12-27): the Advisor recommended upgrades
that never appeared in the Updates list.  The five production cases, as the
classifier and both evidence readers (per host and bulk) see them."""

import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from backend.persistence import models
from backend.services import advisor_evidence as ev
from backend.services import advisor_evidence_bulk as bulk_ev
from backend.services import advisor_fix_kind as fk

NOW = datetime.now(timezone.utc).replace(tzinfo=None)


def _row(name, installed, fixed, state=None):
    return {"package_name": name, "installed_version": installed,
            "fixed_version": fixed, "fix_state": state}  # fmt: skip


T14_KERNELS = ["7.0.0-48-generic", "7.0.0-56-generic"]


@pytest.mark.parametrize(
    "row, kernels, kind",
    [
        # t14: kernel 7.0.0-56 installed, 7.0.0-48 running, no fix_state.
        (
            _row("linux-headers-7.0.0-48", "7.0.0-48.48", "7.0.0-56.56"),
            T14_KERNELS,
            fk.ON_REBOOT,
        ),
        (
            _row("linux-headers-7.0.0-48-generic", "7.0.0-48.48", "7.0.0-56.56"),
            T14_KERNELS,
            fk.ON_REBOOT,
        ),
        # functionallyparanoid.com / license.sysmanage.org (24.04).
        (
            _row("linux-headers-6.8.0-155", "6.8.0-155.155", "6.8.0-163.173"),
            ["6.8.0-155-generic", "6.8.0-163-generic"],
            fk.ON_REBOOT,
        ),
        # The same packages before the newer kernel is installed.
        (
            _row("linux-headers-7.0.0-48", "7.0.0-48.48", "7.0.0-56.56"),
            ["7.0.0-48-generic"],
            fk.NEW_KERNEL,
        ),
        (
            _row("linux-modules-extra-7.0.0-48-generic", "7.0.0-48.48", "7.0.0-56.56"),
            [],
            fk.NEW_KERNEL,
        ),
        # A newer kernel installed, but older than the fix: reboot is not enough.
        (
            _row("linux-tools-7.0.0-48", "7.0.0-48.48", "7.0.0-60.60"),
            T14_KERNELS,
            fk.NEW_KERNEL,
        ),
        # netbsd: pkgsrc's binary repository does not offer the fix.
        (
            _row("chromium", "152.0.7977.82nb3", "157.0.8103.38", "not_in_repo"),
            [],
            fk.NOT_IN_REPO,
        ),
        # macbookair: a newer major release.
        (_row("macos", "15.8.4", "26.0"), [], fk.NEWER_MAJOR),
        (_row("macos", "10.15.7", "10.15.8"), [], fk.UPGRADE),
        (_row("macos", "15.8.3", "15.8.4"), [], fk.UPGRADE),
        # A genuine apt fix.
        (_row("openssl", "3.0.13-0ubuntu3.5", "3.0.13-0ubuntu3.6"), [], fk.UPGRADE),
        # One package for every kernel: upgraded in place.
        (_row("linux-libc-dev", "7.0.0-48.48", "7.0.0-56.56"), [], fk.UPGRADE),
        (
            _row("linux-firmware", "20250901.git-0ubuntu1", "20250901.git-0ubuntu2"),
            [],
            fk.UPGRADE,
        ),
        # The scan's own states win.
        (
            _row(
                "linux-image-7.0.0-48-generic",
                "7.0.0-48.48",
                "7.0.0-56.56",
                "on_reboot",
            ),
            [],
            fk.ON_REBOOT,
        ),
        (_row("openssl", "3.0.13", ""), [], fk.NO_FIX),
        (_row("openssl", "3.0.13", None), [], fk.NO_FIX),
    ],
)
def test_classify(row, kernels, kind):
    assert fk.classify(row, fk.newest_kernel(kernels)) == kind


def test_annotate_consumes_fix_state():
    rows = fk.annotate([_row("openssl", "1", "2", None)], [])
    assert rows == [{"package_name": "openssl", "installed_version": "1",
                     "fixed_version": "2", "fix_kind": fk.UPGRADE}]  # fmt: skip


def test_needs_kernels_only_for_kernel_build_packages():
    assert not fk.needs_kernels([_row("openssl", "1", "2")])
    assert not fk.needs_kernels([_row("linux-headers-7.0.0-48", "7.0.0-48.48", "")])
    assert not fk.needs_kernels(
        [_row("linux-headers-7.0.0-48", "7.0.0-48.48", "7.0.0-56.56", "on_reboot")]
    )
    assert fk.needs_kernels(
        [_row("linux-headers-7.0.0-48", "7.0.0-48.48", "7.0.0-56.56")]
    )


@pytest.mark.parametrize(
    "details, expected",
    [
        ({"installed_kernels": ["7.0.0-56-generic"]}, ["7.0.0-56-generic"]),
        (
            json.dumps({"installed_kernels": ["6.8.0-163-generic"]}),
            ["6.8.0-163-generic"],
        ),
        ("{not json", None),
        ({"kernel_release": "7.0.0-48-generic"}, None),
        (None, None),
    ],
)
def test_reported_kernels(details, expected):
    class Host:  # pylint: disable=too-few-public-methods
        os_details = details

    assert fk.reported_kernels(Host()) == expected


# ------------------------------------------------------ through the readers


def _host(db, fqdn, os_details=None):
    host = models.Host(id=uuid.uuid4(), fqdn=fqdn, active=True,
                       approval_status="approved", platform="Linux",
                       os_details=os_details)  # fmt: skip
    db.add(host)
    db.flush()
    return host


def _scan(db, host, rows):
    scan = models.HostVulnerabilityScan(id=uuid.uuid4(), host_id=host.id,
                                        scanned_at=NOW - timedelta(hours=1))  # fmt: skip
    db.add(scan)
    db.flush()
    for name, installed, fixed, state in rows:
        db.add(models.HostVulnerabilityFinding(
            id=uuid.uuid4(), scan_id=scan.id, vulnerability_id=uuid.uuid4(),
            package_name=name, installed_version=installed, fixed_version=fixed,
            severity="CRITICAL", cvss_score="9.8", fix_state=state))  # fmt: skip


def _package(db, host, name):
    db.add(models.SoftwarePackage(id=uuid.uuid4(), host_id=host.id, package_name=name,
                                  package_version="1", package_manager="apt",
                                  created_at=NOW, updated_at=NOW))  # fmt: skip


def _seed(db):
    headers = ("linux-headers-7.0.0-48", "7.0.0-48.48", "7.0.0-56.56", None)
    # Agent reports its kernels (27.8): 7.0.0-56 installed.
    t14 = _host(db, "t14.example.com",
                json.dumps({"installed_kernels": T14_KERNELS}))  # fmt: skip
    _scan(db, t14, [headers, ("openssl", "3.0.13-1", "3.0.13-2", None)])
    # An older agent: kernels only from its linux-image packages.
    old = _host(db, "old.example.com")
    _package(db, old, "linux-image-7.0.0-48-generic")
    _package(db, old, "linux-image-7.0.0-56-generic")
    _scan(db, old, [headers])
    # No newer kernel installed.
    behind = _host(db, "behind.example.com",
                   json.dumps({"installed_kernels": ["7.0.0-48-generic"]}))  # fmt: skip
    _scan(db, behind, [headers])
    netbsd = _host(db, "netbsd.example.com")
    _scan(
        db, netbsd, [("chromium", "152.0.7977.82nb3", "157.0.8103.38", "not_in_repo")]
    )
    mac = _host(db, "mac.example.com")
    _scan(db, mac, [("macos", "15.8.4", "26.0", None)])
    db.commit()
    return {"t14": t14, "old": old, "behind": behind, "netbsd": netbsd, "mac": mac}


EXPECTED = {
    "t14": {"linux-headers-7.0.0-48": fk.ON_REBOOT, "openssl": fk.UPGRADE},
    "old": {"linux-headers-7.0.0-48": fk.ON_REBOOT},
    "behind": {"linux-headers-7.0.0-48": fk.NEW_KERNEL},
    "netbsd": {"chromium": fk.NOT_IN_REPO},
    "mac": {"macos": fk.NEWER_MAJOR},
}


def _kinds(tables):
    rows = tables["sm_vuln_finding"]
    assert all("fix_state" not in r for r in rows)
    return {r["package_name"]: r["fix_kind"] for r in rows}


def test_per_host_reader_classifies(session):
    hosts = _seed(session)
    for name, host in hosts.items():
        _evidence, tables = ev.gather(session, host, {}, {"vuln"})
        assert _kinds(tables) == EXPECTED[name], name


def test_bulk_reader_classifies_the_same(session):
    hosts = _seed(session)
    chunk = bulk_ev.Chunk(session, list(hosts.values()), {"vuln"})
    for name, host in hosts.items():
        _evidence, tables = ev.gather(session, host, {}, {"vuln"}, bulk=chunk)
        assert _kinds(tables) == EXPECTED[name], name


# 2026-12-27: production nextcloud ran 6.8.0-139; its agent reported 6.8.0-163
# installed while its package inventory listed only the running kernel's
# packages.  The vuln engine's kernel_scope (pending_kernel, which now reads
# the agent's installed_kernels too) marks these findings on_reboot by the
# same rule: the fix's kernel build no newer than the newest installed one.
NEXTCLOUD_KERNELS = ["6.8.0-163-generic", "6.8.0-155-generic", "6.8.0-139-generic"]


@pytest.mark.parametrize(
    "fixed, kind",
    [
        ("6.8.0-163.163", fk.ON_REBOOT),
        ("6.8.0-142.142", fk.ON_REBOOT),
        ("6.8.0-170.170", fk.NEW_KERNEL),
    ],
)
def test_kernel_reported_only_by_the_agent_matches_the_vuln_engine(fixed, kind):
    row = _row("linux-modules-extra-6.8.0-139-generic", "6.8.0-139.139", fixed)
    assert fk.classify(row, fk.newest_kernel(NEXTCLOUD_KERNELS)) == kind


# The ABI pattern was rewritten to run in linear time (SonarQube, super-linear
# backtracking): it must find exactly what the old pattern found.
_OLD_ABI = r"(\d+)\.(\d+)\.(\d+)-(\d+)"


@pytest.mark.parametrize(
    "text",
    [
        "linux-headers-7.0.0-56-generic",
        "linux-modules-6.8.0-1012-aws",
        "7.0.0-56.56",
        "x17.0.0-56",
        "1.2.3.4-5",
        "12.34.56-78.9.10.11-12",
        "linux-image-6.8.0",
        "6.8.0-",
        "",
        "1" * 50,
        "1.2.3-" + "4" * 30,
        "linux-headers-" + "9" * 40 + ".0.0-1",
    ],
)
def test_the_kernel_abi_pattern_finds_what_it_always_found(text):
    old = re.search(_OLD_ABI, text)
    assert fk._abi(text) == (  # pylint: disable=protected-access
        tuple(int(x) for x in old.groups()) if old else None
    )


def test_a_long_run_of_digits_is_not_quadratic():
    hostile = "linux-" + "1" * 200_000 + ".2.3"
    started = time.monotonic()
    assert fk.kernel_package_abi(hostile) is None
    assert fk._abi("1." * 100_000) is None  # pylint: disable=protected-access
    # The old pattern took minutes on this input; linear is milliseconds.
    assert time.monotonic() - started < 2.0
