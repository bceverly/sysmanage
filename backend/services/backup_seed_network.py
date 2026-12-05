# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Whose network settings an installer seed's restore keeps (ROADMAP 27.2).

A clone, a migration and a rebuild over PXE are installed from a seed that
restate's ``autoinstall`` writes on the storage host.  Its installer runs
``restate restore --root /target`` from the snapshot's kit, and restate
decides the network on its own: a copy (``--as NAME``) keeps only the
installer's ``/etc/netplan``; a rebuild as the host itself gets the
snapshot's network back whole.  ``autoinstall`` takes no option for it.

The operator chooses instead (``keep_network``), and this module puts the
choice into the seed's restore line before the seed is served:

* keep: each of the target's network settings is left out of the restore
  (``--exclude``), so the machine keeps what its installer gave it.  Not
  ``--keep-network``: the restate that runs is the one in the snapshot's kit
  (the source's, as it was at capture), which may be older than 4.1.0.2 and
  would refuse the option -- and with it the whole install.  ``--exclude``
  is understood by every restate that can restore a copy.
* do not keep: the snapshot's own network settings come back too (the
  ``--exclude /etc/netplan`` restate adds for a copy is taken out).

A seed without that restore line is refused rather than installed with a
network the operator did not choose.
"""

import re
from typing import List, Optional

# What the installer's restore leaves out to keep the machine's own network:
# restate's ``--keep-network`` list (netplan, NetworkManager, networkd,
# ifupdown, /etc/sysconfig, macOS SystemConfiguration), and cloud-init's
# settings, which can write a network configuration of their own at boot.
NETWORK_PATHS = (
    "/etc/netplan",
    "/etc/NetworkManager/system-connections",
    "/etc/systemd/network",
    "/etc/network/interfaces",
    "/etc/network/interfaces.d",
    "/etc/sysconfig/network-scripts",
    "/etc/sysconfig/network",
    "/etc/cloud/cloud.cfg.d",
)
# The installer's restore, as restate writes it into the seed's
# late-commands (``rs_image_restore_command``: ``"$r" restore --root DEST``).
RESTORE = "restore --root /target"
# A path runs to the first space, quote or backslash (the seed's YAML
# quoting around the line), or to its end.
_EXCLUDE = re.compile(r" --exclude ([^\s\"'\\]+)")


class SeedNetworkError(Exception):
    """The seed has no restore line the choice can be put into."""


def _excluded(line: str) -> List[str]:
    return _EXCLUDE.findall(line)


def _keep(line: str) -> str:
    have = set(_excluded(line))
    add = "".join(f" --exclude {path}" for path in NETWORK_PATHS if path not in have)
    return line.replace(RESTORE, RESTORE + add, 1)


def _restore_network(line: str) -> str:
    return re.sub(r" --exclude /etc/netplan(?=[\s\"'\\]|$)", "", line)


def apply(seed: str, keep_network: Optional[bool]) -> str:
    """The seed with the operator's network choice in its restore line(s).
    ``None`` (a request from before the choice existed) leaves it as
    restate wrote it."""
    if keep_network is None:
        return seed
    lines = seed.split("\n")
    found = False
    for index, line in enumerate(lines):
        if RESTORE not in line:
            continue
        found = True
        lines[index] = _keep(line) if keep_network else _restore_network(line)
    if not found:
        raise SeedNetworkError(RESTORE)
    return "\n".join(lines)
