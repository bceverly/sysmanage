# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The release-upgrade method vocabulary the server shares with the agent.

ROADMAP 28.16 (G24 / E20): the server named methods from the OS name and
the agent ran its own, and the two lists drifted -- RHEL family hosts were
sent Fedora's ``dnf-system-upgrade``, Debian was sent Ubuntu's
``do-release-upgrade``, and NetBSD was offered an upgrade nothing ran.  The
agent now reports the method it would use (capability report section
``release_upgrade``), in exactly these words.

``METHODS`` and ``REASONS`` must equal sysmanage-agent's
``operations/release_upgrade.py`` ``METHODS`` and the reason codes in
``operations/release_upgrade_probe.py``.  Each repository pins both tuples in
a test, and compares them with the other repository's file when the two
checkouts sit side by side (tests/test_release_upgrade_methods.py here), so
a name added on one side only fails a build.

Pure: no imports beyond ``os_family``'s family constants.
"""

import re
from typing import Optional

from backend.services import os_family

UBUNTU = "do-release-upgrade"
DEBIAN = "debian-full-upgrade"
FEDORA = "dnf-system-upgrade"
LEAPP = "leapp"
AMAZON = "dnf-releasever"
TUMBLEWEED = "zypper-dup"
LEAP = "zypper-dup-releasever"
SLES = "zypper-migration"
ALPINE = "apk-branch"
FREEBSD = "freebsd-update"
OPENBSD = "openbsd-sysupgrade"
NETBSD = "netbsd-sysupgrade"
MACOS = "macos-startosinstall"
WINDOWS = "windows-feature-update"

METHODS = (
    "do-release-upgrade",
    "debian-full-upgrade",
    "dnf-system-upgrade",
    "leapp",
    "dnf-releasever",
    "zypper-dup",
    "zypper-dup-releasever",
    "zypper-migration",
    "apk-branch",
    "freebsd-update",
    "openbsd-sysupgrade",
    "netbsd-sysupgrade",
    "macos-startosinstall",
    "windows-feature-update",
)

# Why a host cannot run its release upgrade (the agent's codes).
REASONS = (
    "rolling_release",
    "no_in_place_upgrade",
    "needs_volume_owner",
    "windows_server",
    "missing_tool",
    "unsupported_os",
)

# The methods that need the target release named (the rest find it).
NEEDS_TARGET = frozenset({DEBIAN, FEDORA, LEAP, ALPINE, FREEBSD, NETBSD})

# The ``package_manager`` an update scan reports for a detected release
# upgrade (backend/api/updates/constants.py) -> the method that applies it.
ROW_METHODS = {
    "ubuntu-release": UBUNTU,
    "fedora-release": FEDORA,
    "opensuse-release": LEAP,
    "macos-upgrade": MACOS,
    "macOS Update": MACOS,
    "windows-upgrade": WINDOWS,
    "openbsd-upgrade": OPENBSD,
    "freebsd-upgrade": FREEBSD,
    "alpine-release": ALPINE,
    "netbsd-upgrade": NETBSD,
}

_SUSE_ENTERPRISE = ("sles", "sled", "sles_sap")


def _linux_method(identity: os_family.OsIdentity) -> Optional[str]:
    family, distro = identity.family, identity.distro
    by_family = {
        os_family.UBUNTU: UBUNTU,
        os_family.DEBIAN: DEBIAN,
        os_family.FEDORA: FEDORA,
        os_family.RHEL: LEAPP,
        os_family.AMAZON: AMAZON,
        os_family.ALPINE: ALPINE,
    }
    if family in by_family:
        return by_family[family]
    if family == os_family.SUSE:
        if distro in _SUSE_ENTERPRISE:
            return SLES
        return TUMBLEWEED if "tumbleweed" in distro or "slowroll" in distro else LEAP
    return None


def expected_method(identity: os_family.OsIdentity) -> Optional[str]:
    """The method a host of this OS uses, from the resolver alone -- for an
    agent too old to report its own.  None for Arch (rolling) and an
    unknown OS."""
    by_platform = {
        os_family.FREEBSD: FREEBSD,
        os_family.OPENBSD: OPENBSD,
        os_family.NETBSD: NETBSD,
        os_family.MACOS: MACOS,
        os_family.WINDOWS: WINDOWS,
    }
    if identity.family in by_platform:
        return by_platform[identity.family]
    return _linux_method(identity)


_VERSION_IN_TEXT = re.compile(r"\d[\w.\-]*")


def version_from_row(text: Optional[str]) -> Optional[str]:
    """``"Fedora 43"`` -> ``"43"``; ``"openSUSE 16.0"`` -> ``"16.0"``: the
    target version inside an update scan's ``available_version``."""
    match = _VERSION_IN_TEXT.search(str(text or ""))
    return match.group(0) if match else None


# Methods offered only when something names a newer release (the agent's
# report or an update-scan row): the tool would find its own target, but with
# none named there is nothing to upgrade to, and an untargeted start ran
# anyway (x13s, an Insider host offered no feature update, production
# 2026-12-20).
OFFER_LISTED = frozenset({UBUNTU, OPENBSD, MACOS, WINDOWS})

# The package that provides a method's tool when the agent reports it
# ``missing_tool``, installed through the ordinary package install.  Only
# where installing it is the whole fix: leapp needs the ELevate repository
# added first, SUSEConnect a registered system, freebsd-update is base.
TOOL_PACKAGES = {
    NETBSD: "sysupgrade",  # pkgsrc sysutils/sysupgrade, through pkgin
    UBUNTU: "ubuntu-release-upgrader-core",
}

_WINDOWS_FEATURE_VERSION = re.compile(r"\bversion\s+(\d{2}H\d)\b", re.IGNORECASE)
_WINDOWS_BUILD = re.compile(r"\b(\d{5}(?:\.\d{1,6})?)\b")


def windows_target(title: Optional[str]) -> Optional[str]:
    """The release a Windows feature-update row offers: ``25H2`` from
    "Windows 11, version 25H2", else its build number.  None for an Insider
    flight -- SysManage never offers preview builds as a release upgrade --
    and for a title naming neither (a bare "Windows 11" would match every
    update the agent's title filter sees)."""
    text = str(title or "")
    if "insider" in text.lower():
        return None
    for pattern in (_WINDOWS_FEATURE_VERSION, _WINDOWS_BUILD):
        match = pattern.search(text)
        if match:
            return match.group(1).upper()
    return None


def target_from_row(
    package_manager: Optional[str], text: Optional[str]
) -> Optional[str]:
    """The target an update-scan row names, read the way its method needs."""
    if ROW_METHODS.get(package_manager or "") == WINDOWS:
        return windows_target(text)
    return version_from_row(text)


_CODE = re.compile(r"^[a-z][a-z0-9_]{0,39}\Z")
_VERSION = re.compile(r"^[A-Za-z0-9._-]{1,50}\Z")
_RESULT_STATUSES = ("succeeded", "failed")


def _text(value, limit: int) -> Optional[str]:
    return value[:limit] if isinstance(value, str) and value else None


def _last_result(value) -> Optional[dict]:
    """The agent's record of an upgrade finished after its reboot."""
    if not isinstance(value, dict) or value.get("status") not in _RESULT_STATUSES:
        return None
    return {
        "status": value["status"],
        "job_id": _text(value.get("job_id"), 64),
        "method": value.get("method") if value.get("method") in METHODS else None,
        "to_version": _text(value.get("to_version"), 50),
        "detail": _text(value.get("detail"), 2000),
        "finished_at": _text(value.get("finished_at"), 40),
    }


def normalize_section(value) -> Optional[dict]:
    """The capability report's ``release_upgrade`` section, reduced to what
    the server stores, or None when absent or unreadable.  Every value came
    off the wire: a method outside the vocabulary, a reason that is not a
    code, or a target that is not a version is dropped, never stored."""
    if not isinstance(value, dict):
        return None
    method = value.get("method")
    method = method if method in METHODS else None
    reason = value.get("reason")
    reason = reason if isinstance(reason, str) and _CODE.match(reason) else None
    targets = [
        str(t) for t in (value.get("targets") or [])[:10]
        if isinstance(t, str) and _VERSION.match(t)
    ]  # fmt: skip
    section = {
        "method": method,
        "supported": bool(value.get("supported")) and method is not None,
        "reason": reason,
        "tool": _text(value.get("tool"), 80),
        "current": _text(value.get("current"), 50) or "",
        "targets": targets,
        "needs_target": method in NEEDS_TARGET,
        # The agent could not learn what is newer yet (Ubuntu: no
        # announcement, meta-release file never read): not "up to date".
        "targets_unknown": value.get("targets_unknown") is True,
    }
    if not section["supported"] and section["reason"] is None:
        section["reason"] = "unsupported_os"
    last = _last_result(value.get("last_result"))
    if last is not None:
        section["last_result"] = last
    return section
