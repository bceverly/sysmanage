# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What a vulnerability finding's fix needs, for the advisor (2026-12-27).

The advisor's ``sm_vuln_finding`` view carries ``fix_kind`` so its rules can
recommend only what the host can do.  Production showed why "has a fixed
version" is not enough: "Upgrade linux-headers-7.0.0-48 to 7.0.0-56.56" (no
upgrade of that package can exist, and kernel 7.0.0-56 was already
installed), "Upgrade chromium to 157.0.8103.38" on NetBSD (pkgsrc's binary
repository does not offer it) and "Upgrade macos from 15.8.4 to 26.0" (a new
major release, not an update).

The kinds follow the vulnerabilities page (the vuln engine's fix_counts:
fixable, on_reboot, not_in_repo, no_fix, with newer_major apart), finding by
finding:

* ``none``        -- no fixed version released;
* ``on_reboot``   -- the fix is installed and the next boot activates it
                     (the scan's ``fix_state``), including a package named for
                     one kernel build (linux-headers-<abi>, linux-modules-<abi>
                     -generic, ...) when an installed newer kernel carries the
                     fix: such a package is never upgraded, its kernel is
                     replaced;
* ``not_in_repo`` -- fixed upstream, not offered by the host's repository;
* ``newer_major`` -- macOS fixed only in a newer major release;
* ``new_kernel``  -- a kernel-build package whose fix needs a newer kernel
                     than any installed: install that kernel (the kernel
                     metapackage), there is no upgrade of the package itself;
* ``upgrade``     -- an upgrade from the host's own repositories applies it.
"""

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy.orm import Session

from backend.persistence import models

UPGRADE = "upgrade"
ON_REBOOT = "on_reboot"
NOT_IN_REPO = "not_in_repo"
NEWER_MAJOR = "newer_major"
NEW_KERNEL = "new_kernel"
NO_FIX = "none"

# The vuln engine's names for the same things (feeds_macos.pxi, fix_counts.pxi).
MACOS_PACKAGE = "macos"
_NOT_UPDATE_STATES = (ON_REBOOT, NOT_IN_REPO)
# A kernel build's ABI, "7.0.0-56" in "linux-headers-7.0.0-56-generic" or in
# the version "7.0.0-56.56" (the vuln engine's kernel_scope.pxi pattern):
# four whole runs of digits joined by ".", "." and "-".  Found by walking
# the runs of digits rather than one pattern with four runs in it, so it is
# linear on any input (SonarQube flagged the pattern twice, 2026-12-28 and
# 2026-12-29).  Same matches as (?<!\d)(\d+)\.(\d+)\.(\d+)-(\d+).
_DIGITS = re.compile(r"\d+")
_ABI_JOINS = (".", ".", "-")
# Named like kernel packages, but one package for every kernel: upgraded in place.
_NOT_KERNEL_BUILDS = ("linux-libc-dev", "linux-firmware")


def _abi(text) -> Optional[Tuple[int, ...]]:
    text = str(text or "")
    runs = [(m.start(), m.end()) for m in _DIGITS.finditer(text)]
    for first in range(len(runs) - 3):
        group = runs[first : first + 4]
        if all(
            group[i + 1][0] == group[i][1] + 1 and text[group[i][1]] == join
            for i, join in enumerate(_ABI_JOINS)
        ):
            return tuple(int(text[a:b]) for a, b in group)
    return None


def kernel_package_abi(name) -> Optional[Tuple[int, ...]]:
    """The kernel build a package belongs to, when its NAME carries one."""
    name = str(name or "").lower()
    if not name.startswith("linux-") or name.startswith(_NOT_KERNEL_BUILDS):
        return None
    return _abi(name)


def _macos_major(version) -> Optional[Tuple[int, int]]:
    """As the vuln engine's macos_major: (15, 0) for 15.8.3, (10, 15) for 10.15.7."""
    parts = str(version or "").strip().split(".")
    if not parts[0].isdigit():
        return None
    if parts[0] == "10" and len(parts) > 1 and parts[1].isdigit():
        return (10, int(parts[1]))
    return (int(parts[0]), 0)


def newer_major(package_name, installed, fixed) -> bool:
    """Whether a finding is the macOS OS fixed only in a newer major release."""
    if str(package_name or "").lower() != MACOS_PACKAGE or not fixed:
        return False
    have, fix = _macos_major(installed), _macos_major(fixed)
    return have is not None and fix is not None and fix > have


def newest_kernel(kernels: Iterable[str]) -> Optional[Tuple[int, ...]]:
    """The newest kernel ABI among releases or package names, or None."""
    found = [abi for abi in (_abi(k) for k in kernels or ()) if abi]
    return max(found) if found else None


def _kernel_kind(own, fixed, newest) -> str:
    if newest is None:
        return NEW_KERNEL
    if fixed is not None:
        return ON_REBOOT if newest >= fixed else NEW_KERNEL
    return ON_REBOOT if newest > own else NEW_KERNEL


def classify(row: Dict[str, Any], newest: Optional[Tuple[int, ...]]) -> str:
    """One finding's ``fix_kind``; ``newest`` is the newest installed kernel."""
    fixed = row.get("fixed_version")
    if not fixed:
        return NO_FIX
    state = row.get("fix_state")
    if state in _NOT_UPDATE_STATES:
        return state
    if newer_major(row.get("package_name"), row.get("installed_version"), fixed):
        return NEWER_MAJOR
    own = kernel_package_abi(row.get("package_name"))
    if own is None:
        return UPGRADE
    return _kernel_kind(own, _abi(fixed), newest)


def needs_kernels(rows: Iterable[Dict[str, Any]]) -> bool:
    """Whether classifying these rows needs the host's installed kernels."""
    return any(
        row.get("fixed_version")
        and row.get("fix_state") not in _NOT_UPDATE_STATES
        and kernel_package_abi(row.get("package_name"))
        for row in rows
    )


def annotate(
    rows: List[Dict[str, Any]], kernels: Iterable[str]
) -> List[Dict[str, Any]]:
    """Set each row's ``fix_kind`` (``fix_state`` is consumed, not passed on)."""
    newest = newest_kernel(kernels)
    for row in rows:
        row["fix_kind"] = classify(row, newest)
        row.pop("fix_state", None)
    return rows


def reported_kernels(host) -> Optional[List[str]]:
    """The installed kernels the agent itself reports (27.8), if it does."""
    details = getattr(host, "os_details", None)
    if isinstance(details, str):
        try:
            details = json.loads(details)
        except (ValueError, RecursionError):
            return None
    kernels = details.get("installed_kernels") if isinstance(details, dict) else None
    return [str(k) for k in kernels] if isinstance(kernels, list) else None


def kernels_by_host(db: Session, hosts) -> Dict[str, List[str]]:
    """``{host id: installed kernels}``: the agent's list where it sends one,
    else its linux-image packages -- ONE query for all hosts that need it."""
    out: Dict[str, List[str]] = {}
    unreported = []
    for host in hosts:
        kernels = reported_kernels(host)
        if kernels is None:
            unreported.append(host.id)
        else:
            out[str(host.id)] = kernels
    if unreported:
        package = models.SoftwarePackage
        rows: List[Any] = (
            db.query(package.host_id, package.package_name)
            .filter(package.host_id.in_(unreported),
                    package.package_name.like("linux-image-%"))
            .all()
        )  # fmt: skip
        for host_id, name in rows:
            out.setdefault(str(host_id), []).append(str(name))
    return out
