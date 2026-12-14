# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The OS-upgrade package managers are the ones an agent emits (28.16 G24)."""

from backend.api.updates.constants import (
    OS_UPGRADE_LABELS,
    OS_UPGRADE_PACKAGE_MANAGERS,
)


def test_every_listed_manager_maps_to_a_release_upgrade_method():
    from backend.services.release_upgrade_methods import ROW_METHODS  # noqa: PLC0415

    for manager in OS_UPGRADE_PACKAGE_MANAGERS:
        assert manager in ROW_METHODS


def test_every_emitted_manager_is_listed_with_its_os():
    for manager in (
        "ubuntu-release",
        "fedora-release",
        "opensuse-release",
        "macos-upgrade",
        "windows-upgrade",
        "openbsd-upgrade",
        "freebsd-upgrade",
        "alpine-release",
        "netbsd-upgrade",
    ):
        assert manager in OS_UPGRADE_PACKAGE_MANAGERS
    assert OS_UPGRADE_LABELS["ubuntu-release"] == "Ubuntu"
