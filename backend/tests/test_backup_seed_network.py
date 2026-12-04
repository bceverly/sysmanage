# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The operator's network choice in an installer seed's restore (27.2)."""

import pytest

from backend.services import backup_seed_network as seed_network

COPY = (
    '    - "if [ -n \\"$r\\" ]; then \\"$r\\" restore --root /target --exclude '
    '/etc/fstab --as \\"$c\\" --exclude /etc/netplan /run/restate/image; fi"'
)
ITSELF = (
    '    - "\\"$r\\" restore --root /target --exclude /etc/fstab /run/restate/image"'
)
SEED = "#cloud-config\nautoinstall:\n  late-commands:\n{line}\n"


def test_keeping_the_network_leaves_each_of_its_settings_out_once():
    out = seed_network.apply(SEED.format(line=COPY), True)
    line = out.splitlines()[3]
    for path in seed_network.NETWORK_PATHS:
        assert line.count(f"--exclude {path} ") == 1, path
    # /etc/network/interfaces and interfaces.d are two paths, not one.
    assert "--exclude /etc/network/interfaces.d " in line
    assert seed_network.apply(out, True) == out  # applying twice changes nothing


def test_a_rebuild_as_itself_can_keep_the_installers_network_too():
    line = seed_network.apply(SEED.format(line=ITSELF), True).splitlines()[3]
    assert "--exclude /etc/netplan " in line and "--exclude /etc/fstab " in line


def test_not_keeping_it_brings_the_snapshots_network_back():
    out = seed_network.apply(SEED.format(line=COPY), False)
    assert "/etc/netplan" not in out
    assert '--as \\"$c\\" /run/restate/image' in out  # the rest as restate wrote it
    assert "--exclude /etc/fstab" in out


def test_a_request_from_before_the_choice_leaves_the_seed_alone():
    seed = SEED.format(line=COPY)
    assert seed_network.apply(seed, None) == seed


def test_a_seed_with_no_restore_is_refused():
    with pytest.raises(seed_network.SeedNetworkError):
        seed_network.apply("#cloud-config\n", True)
    with pytest.raises(seed_network.SeedNetworkError):
        seed_network.apply("#cloud-config\n", False)
