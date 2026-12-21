# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Proof that a host a parent reports as its VM really is that VM (28.5).

Bryan's decision (2026-12-20): a parent host may claim an approved host
that has no parent -- and later have it released when it stops listing
it -- only when a MAC address the parent reports for the VM is one of the
child host's OWN reported network interfaces.  A name match alone claims
nothing and releases nothing.

Which hypervisors give a MAC (the parent's child-host list):

* KVM / libvirt: ``virsh domiflist`` per domain;
* LXD: ``volatile.<nic>.hwaddr`` and the running state's ``hwaddr``;
* bhyve (vm-bhyve): ``network<N>_mac`` in the VM's configuration;
* VirtualBox (macOS / NetBSD desktop listing): ``macaddress<N>``.

vmm (OpenBSD) and WSL report none (vmd makes a new MAC each boot unless
``lladdr`` is set, and a WSL instance has no MAC of its own on the
parent): such children are never claimed on the parent's word.  The ones
SysManage creates itself are linked by the auto-approve token instead
(proof ``token``).
"""

import json
import re
from typing import Iterable, List, Optional, Set

MAX_MACS = 16
PROOF_MAC = "mac"
PROOF_TOKEN = "token"
# Links whose host a parent may release by no longer listing the VM.
RELEASABLE_PROOFS = (PROOF_MAC, PROOF_TOKEN)

_HEX = re.compile(r"^[0-9a-f]{12}\Z")
_NOT_A_NIC = {"000000000000", "ffffffffffff"}


def normalize_mac(value) -> Optional[str]:
    """``aa:bb:cc:dd:ee:ff`` from any common spelling (``AA-BB-..``,
    ``aabb.ccdd.eeff``, ``080027AABBCC``), or None for anything else and
    for the all-zero and broadcast addresses."""
    if not isinstance(value, str) or len(value) > 32:
        return None
    digits = re.sub(r"[:\-.]", "", value.strip().lower())
    if not _HEX.match(digits) or digits in _NOT_A_NIC:
        return None
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2))


def clean_macs(values) -> List[str]:
    """The valid, distinct MAC addresses of a report, at most ``MAX_MACS``."""
    if not isinstance(values, (list, tuple)):
        return []
    out: List[str] = []
    for value in values[: MAX_MACS * 4]:
        mac = normalize_mac(value)
        if mac and mac not in out:
            out.append(mac)
        if len(out) >= MAX_MACS:
            break
    return out


def dump_macs(macs: Iterable[str]) -> Optional[str]:
    """The column value for ``host_child.mac_addresses``."""
    macs = list(macs)
    return json.dumps(macs) if macs else None


def stored_macs(child) -> List[str]:
    """The MAC addresses stored on a ``HostChild`` row."""
    raw = getattr(child, "mac_addresses", None)
    if not raw:
        return []
    try:
        return clean_macs(json.loads(raw))
    except (TypeError, ValueError):
        return []


def host_macs(session, host_id) -> Set[str]:
    """The MAC addresses the host's own agent reported for its interfaces."""
    # pylint: disable-next=import-outside-toplevel
    from backend.persistence.models import NetworkInterface

    rows = (
        session.query(NetworkInterface.mac_address)
        .filter(NetworkInterface.host_id == host_id)
        .all()
    )
    return {mac for (value,) in rows if (mac := normalize_mac(value))}


def mac_proves(session, host_id, macs: Iterable[str]) -> bool:
    """Whether one of ``macs`` is one of the host's own interfaces."""
    wanted = set(clean_macs(list(macs)))
    return bool(wanted) and bool(wanted & host_macs(session, host_id))
