# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Constants for package update management."""

# The ``package_manager`` values an agent reports for an OS release upgrade
# (as opposed to a package update), with the OS each covers.  Only values a
# shipped agent emits (28.16 G24); ``alpine-release`` and ``netbsd-upgrade``
# come from agents that read the vendor's release index (28.16 wave 6).
# ``ubuntu-release`` is Ubuntu only (do-release-upgrade).  Every other OS
# (Debian, the RHEL family, Amazon Linux, SLES) is offered a
# release upgrade from the agent's capability report instead
# (/os-upgrades/hosts, services/release_upgrade_service); these rows map to
# methods in services/release_upgrade_methods.ROW_METHODS.
OS_UPGRADE_LABELS = {
    "ubuntu-release": "Ubuntu",
    "fedora-release": "Fedora",
    "opensuse-release": "openSUSE",
    "macos-upgrade": "macOS",
    # Reported by agents before macos-upgrade replaced it; kept so their
    # rows still count as OS upgrades.
    "macOS Update": "macOS",
    "windows-upgrade": "Windows",
    "openbsd-upgrade": "OpenBSD",
    "freebsd-upgrade": "FreeBSD",
    "alpine-release": "Alpine Linux",
    "netbsd-upgrade": "NetBSD",
}

OS_UPGRADE_PACKAGE_MANAGERS = list(OS_UPGRADE_LABELS)
