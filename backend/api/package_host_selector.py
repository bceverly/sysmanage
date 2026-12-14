# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Host selection utilities for package operations.

This module provides functions for finding appropriate hosts to perform
package-related operations based on OS and version criteria.
"""

import json
import random
from typing import List, Optional

from sqlalchemy.orm import Session

from backend.persistence.models import Host
from backend.services import os_family

# The (os_name, os_version) <-> host convention lives HERE and nowhere else.
# An agent reports a DISTRIBUTION ("Ubuntu" / "26.04", "Rocky Linux" / "9.5":
# the unstripped os-release NAME and VERSION_ID) or, off Linux, its platform
# ("FreeBSD" / "14.2-RELEASE-p1").  The host record stores a PLATFORM ("Linux")
# plus a platform_release that spells the distro differently ("Rocky 9.5",
# "Red Hat Enterprise 9.4").  Comparing those field-for-field is the bug that
# made every Linux host re-send its entire ~89k package catalog forever:
# handle_packages_batch_start rejected the batch with os_mismatch, so the
# catalog never landed, so it was re-requested on the next OS update,
# indefinitely.  A substring table of distro names then fixed Ubuntu only
# (ROADMAP 28.16 G2: Debian, Fedora, RHEL, Rocky, Oracle, Amazon, Alpine and
# Arch were still refused), so both sides now go through the one OS resolver.

# Kept for callers and tests that list the distros by their display name.
LINUX_DISTROS = [
    "Ubuntu",
    "Debian GNU/Linux",
    "CentOS Stream",
    "Fedora Linux",
    "Red Hat Enterprise Linux",
    "Rocky Linux",
    "AlmaLinux",
    "Oracle Linux Server",
    "Amazon Linux",
    "openSUSE Leap",
    "openSUSE Tumbleweed",
    "SLES",
    "Alpine Linux",
    "Arch Linux",
]

# BSD variants: platform matches os_name, platform_release contains version only
BSD_VARIANTS = ["FreeBSD", "NetBSD", "OpenBSD"]


def claimed_identity(os_name: str, os_version: str) -> os_family.OsIdentity:
    """The OS an agent's catalog report names, through the shared resolver."""
    return os_family.from_name(os_name, os_version)


def _version_matches(
    host_os: os_family.OsIdentity, claim: os_family.OsIdentity, release: str, raw: str
) -> bool:
    """Same release?  macOS and Arch (rolling) are matched on the OS alone."""
    if host_os.family in (os_family.MACOS, os_family.ARCH) or not raw:
        return True
    if host_os.version and claim.version:
        return host_os.version.startswith(claim.version)
    return release.startswith(raw) or f" {raw}" in release


def host_matches_os(host: Host, os_name: str, os_version: str) -> bool:
    """Does ``host`` actually run the OS an agent claims to report packages for?

    Deliberately permissive when the host's OS is not yet known: a host that has
    registered but not yet reported platform details must not have its packages
    rejected, because that failure mode is silent and self-perpetuating.  The
    same goes for a host whose OS the resolver does not recognize.
    """
    platform = (host.platform or "").strip()
    release = (host.platform_release or "").strip()
    if not platform or not release:
        return True  # unknown OS on the host record: nothing to contradict

    host_os = os_family.os_family(host)
    claim = claimed_identity(os_name, os_version)
    if os_family.UNKNOWN in (claim.family, host_os.family):
        # Neither side is recognizable: the legacy shapes, compared as strings.
        if platform == "Linux":
            return release.startswith(f"{os_name} {os_version}")
        return platform == os_name and release.startswith(os_version)
    if (host_os.family, host_os.distro) != (claim.family, claim.distro):
        return False
    return _version_matches(host_os, claim, release, (os_version or "").strip())


def find_hosts_for_os(db: Session, os_name: str, os_version: str) -> List[Host]:
    """
    Find active, approved hosts matching the specified OS and version.

    Args:
        db: Database session
        os_name: Operating system name as the agent reports it (e.g. "Ubuntu",
            "Rocky Linux", "FreeBSD", "Windows")
        os_version: Operating system version (e.g., "24.04", "14.3", "11")

    Returns:
        List of matching hosts

    The platform narrows the query in SQL; the distro and version are then
    matched by :func:`host_matches_os`, so the two can never disagree.
    """
    claim = claimed_identity(os_name, os_version)
    query = db.query(Host).filter(
        Host.active.is_(True),
        Host.approval_status == "approved",
    )
    query = query.filter(Host.platform == ("Linux" if claim.is_linux else os_name))
    return [
        host
        for host in query.all()
        if host.platform
        and host.platform_release
        and host_matches_os(host, os_name, os_version)
    ]


def score_host(host: Host) -> int:
    """
    Score a host based on the number of package managers available.

    Hosts with more package managers get higher scores, making them more
    likely to be selected for package operations.

    Args:
        host: The host to score

    Returns:
        Integer score (higher is better)
    """
    base_score = 1  # Every host gets a base score

    # Parse enabled shells to count package managers
    if host.enabled_shells:
        try:
            enabled_shells = json.loads(host.enabled_shells)
            # Count optional package managers (homebrew, chocolatey, etc.)
            optional_managers = 0
            for shell_name in enabled_shells:
                shell_lower = shell_name.lower()
                if any(
                    mgr in shell_lower
                    for mgr in [
                        "homebrew",
                        "brew",
                        "chocolatey",
                        "choco",
                        "flatpak",
                        "snap",
                        "pip",
                        "npm",
                    ]
                ):
                    optional_managers += 1
            return base_score + optional_managers
        except (json.JSONDecodeError, TypeError):
            pass

    return base_score


def select_best_host(hosts: List[Host]) -> Optional[Host]:
    """
    Select the best host from a list, with bias towards hosts with more package managers.

    Uses weighted random selection where hosts with higher scores (more package managers)
    are more likely to be selected.

    Args:
        hosts: List of candidate hosts

    Returns:
        Selected host, or None if the list is empty
    """
    if not hosts:
        return None

    if len(hosts) == 1:
        return hosts[0]

    # Calculate scores for all hosts
    host_scores = [(host, score_host(host)) for host in hosts]

    # Weighted random selection
    total_score = sum(score for _, score in host_scores)
    if total_score == 0:
        # If all scores are 0, just pick randomly
        return random.choice(hosts)  # nosec B311  # NOSONAR

    # Normalize scores to probabilities and select
    rand_value = random.uniform(0, total_score)  # nosec B311  # NOSONAR
    cumulative = 0
    for host, score in host_scores:
        cumulative += score
        if rand_value <= cumulative:
            return host

    # Fallback (should not normally reach here)
    return hosts[0]
