# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Advisory / errata source registry (Phase 14.1).

Declares the vendor advisory feeds the shared catalog is built from -- the
advisory analogue of ``backend/vulnerability/cve_sources.py``.  A refresh runs
**server-global** (once, into the ``shared`` partition), never per-tenant.  The
actual fetch/parse/ingest logic lives in the Pro+ ``advisory_engine`` (moat); this
registry is the OSS-side declaration of what feeds exist.
"""

from typing import Any, Dict

# Advisory feeds, keyed by source id.  ``formats`` lists the advisory-id prefixes
# a source emits (used for classification / display).
ADVISORY_SOURCES: Dict[str, Dict[str, Any]] = {
    "ubuntu": {
        "name": "Ubuntu Security Notices (USN)",
        "base_url": "https://ubuntu.com/security/notices.json",
        "description": "Canonical Ubuntu Security Notices with per-release fixes.",
        "formats": ["USN"],
        "enabled_by_default": True,
    },
    "redhat": {
        "name": "Red Hat Errata (RHSA/RHBA/RHEA)",
        "base_url": "https://security.access.redhat.com/data/oval/v2/",
        "description": "Red Hat security, bugfix, and enhancement advisories.",
        "formats": ["RHSA", "RHBA", "RHEA"],
        "enabled_by_default": True,
    },
    "suse": {
        "name": "SUSE / openSUSE Updates (SUSE-SU / openSUSE-SU)",
        "base_url": "https://www.suse.com/support/update/",
        "description": "SUSE and openSUSE security and recommended updates.",
        "formats": ["SUSE-SU", "openSUSE-SU"],
        "enabled_by_default": True,
    },
    "debian": {
        "name": "Debian Security Advisories (DSA / DLA)",
        "base_url": "https://security-tracker.debian.org/",
        "description": "Debian Security and LTS Advisories with fixed package versions.",
        "formats": ["DSA", "DLA"],
        "enabled_by_default": True,
    },
    "fedora": {
        "name": "Fedora updates (Bodhi)",
        "base_url": "https://bodhi.fedoraproject.org/updates/",
        "description": "Stable security updates for the current Fedora releases.",
        "formats": ["FEDORA"],
        "enabled_by_default": True,
    },
    "alpine": {
        "name": "Alpine Linux security database (secdb)",
        "base_url": "https://secdb.alpinelinux.org/",
        "description": "Per-package security fixes for the newest Alpine branches.",
        "formats": ["secdb"],
        "enabled_by_default": True,
    },
    "freebsd": {
        "name": "FreeBSD ports and packages (VuXML)",
        "base_url": "https://vuxml.freebsd.org/freebsd/vuln.xml.xz",
        "description": "Vulnerabilities in FreeBSD ports and packages, with affected version ranges.",
        "formats": ["VuXML"],
        "enabled_by_default": True,
    },
    "amazon": {
        "name": "Amazon Linux Security Center (ALAS)",
        "base_url": "https://alas.aws.amazon.com/AL2023/",
        "description": (
            "Amazon Linux 2023 and Amazon Linux 2 (ALAS2) security advisories.  "
            "Fetched by an advisory engine that carries the ALAS feed; an older "
            "engine skips it."
        ),
        "formats": ["ALAS"],
        "enabled_by_default": True,
    },
    "openbsd": {
        "name": "OpenBSD Errata (syspatch)",
        "base_url": "https://www.openbsd.org/errata.html",
        "description": (
            "OpenBSD base-system security/reliability errata, signed with "
            "signify(1) and applied with syspatch(8).  Per-host applicability is "
            "reported authoritatively by the agent (syspatch -c), not by version "
            "comparison."
        ),
        "formats": ["OpenBSD-Errata"],
        # On by default since 28.16 (G20): security is on by default, and an
        # OpenBSD host whose errata feed never runs reads as fully patched.
        "enabled_by_default": True,
    },
    "arch": {
        "name": "Arch Linux Security Advisories (ASA)",
        "base_url": "https://security.archlinux.org/advisories/json",
        "description": "Arch Linux security advisories with fixed package versions.",
        "formats": ["ASA"],
        "enabled_by_default": True,
    },
    "oracle": {
        "name": "Oracle Linux Errata (ELSA)",
        "base_url": "https://linux.oracle.com/security/oval/com.oracle.elsa-all.xml.bz2",
        "description": (
            "Oracle Linux security errata, including the Unbreakable Enterprise "
            "Kernel, for Oracle Linux 7 and later."
        ),
        "formats": ["ELSA"],
        "enabled_by_default": True,
    },
}


def default_enabled_sources() -> list:
    """Source ids enabled out of the box (used to seed refresh settings)."""
    return [k for k, v in ADVISORY_SOURCES.items() if v.get("enabled_by_default")]


def is_valid_source(source: str) -> bool:
    """Whether ``source`` is a known advisory feed id."""
    return source in ADVISORY_SOURCES
