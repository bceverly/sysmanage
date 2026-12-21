# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""ROADMAP 28.5, Bryan's decision of 2026-12-20: a parent host claims an
approved host that has no parent only when a MAC address it reports for the
VM is one of that host's own interfaces.  A name match alone claims nothing.

The engine's side (late linking and release when the VM is no longer
listed) is proven in sysmanage-professional-plus
module-source/child_host_handlers_engine/test_child_host_identity.py; this
file covers the OSS helper, approval-time linking and the listing parser.
"""

import uuid
from datetime import datetime, timezone

import pytest

from backend.api import host_approval
from backend.persistence import models
from backend.services import child_host_output_parsers as parsers
from backend.services import child_link_proof as proof

MAC = "52:54:00:12:34:56"


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _host(db, fqdn, **kw):
    host = models.Host(
        fqdn=fqdn,
        active=True,
        status="up",
        approval_status="approved",
        host_token=f"token-{uuid.uuid4().hex}",
        **kw,
    )
    db.add(host)
    db.commit()
    return host


def _nic(db, host, mac):
    db.add(
        models.NetworkInterface(
            host_id=host.id, interface_name="eth0", mac_address=mac, last_updated=_now()
        )
    )
    db.commit()


def _child(db, parent, name, macs=None):
    child = models.HostChild(
        parent_host_id=parent.id,
        child_name=name,
        child_type="kvm",
        hostname=f"{name}.example",
        status="running",
        mac_addresses=proof.dump_macs(macs or []),
        created_at=_now(),
        updated_at=_now(),
    )
    db.add(child)
    db.commit()
    return child


# --- the helper ---------------------------------------------------------------


@pytest.mark.parametrize(
    "value,expected",
    [
        ("52:54:00:12:34:56", MAC),
        ("52-54-00-12-34-56", MAC),
        ("5254.0012.3456", MAC),
        ("525400123456", MAC),
        ("  52:54:00:12:34:56 ", MAC),
        ("00:00:00:00:00:00", None),
        ("ff:ff:ff:ff:ff:ff", None),
        ("52:54:00:12:34", None),
        ("zz:54:00:12:34:56", None),
        (7, None),
        ("x" * 100, None),
    ],
)
def test_macs_are_normalized_or_refused(value, expected):
    assert proof.normalize_mac(value) == expected


def test_clean_macs_dedupes_and_bounds():
    many = [f"52:54:00:00:00:{i:02x}" for i in range(1, 60)]
    assert len(proof.clean_macs(many + many)) == proof.MAX_MACS
    assert proof.clean_macs([MAC, MAC.upper()]) == [MAC]
    assert proof.clean_macs("52:54:00:12:34:56") == []


def test_stored_macs_survive_a_bad_column():
    row = models.HostChild(mac_addresses="not json")
    assert proof.stored_macs(row) == []


def test_mac_proves_only_the_hosts_own_interface(db_session):
    vm = _host(db_session, "vm1.example")
    other = _host(db_session, "vm2.example")
    _nic(db_session, vm, "52-54-00-12-34-56")
    _nic(db_session, other, "52:54:00:99:99:99")
    assert proof.mac_proves(db_session, vm.id, [MAC])
    assert not proof.mac_proves(db_session, vm.id, ["52:54:00:99:99:99"])
    assert not proof.mac_proves(db_session, vm.id, [])


# --- approval-time linking ----------------------------------------------------


def test_approval_never_links_on_a_name_alone(db_session):
    parent = _host(db_session, "hv.example")
    child = _child(db_session, parent, "vm1")  # the parent reported no MAC
    vm = _host(db_session, "vm1.example")
    _nic(db_session, vm, MAC)
    host_approval._link_child_host(db_session, vm)  # pylint: disable=protected-access
    db_session.refresh(vm)
    db_session.refresh(child)
    assert vm.parent_host_id is None and child.child_host_id is None


def test_approval_never_links_on_a_mac_the_host_does_not_have(db_session):
    parent = _host(db_session, "hv.example")
    child = _child(db_session, parent, "vm1", macs=["52:54:00:aa:aa:aa"])
    vm = _host(db_session, "vm1.example")
    _nic(db_session, vm, MAC)
    host_approval._link_child_host(db_session, vm)  # pylint: disable=protected-access
    db_session.refresh(child)
    assert child.child_host_id is None


def test_approval_links_on_a_matching_mac_and_records_the_proof(db_session):
    parent = _host(db_session, "hv.example")
    child = _child(db_session, parent, "vm1", macs=[MAC])
    vm = _host(db_session, "vm1.example")
    _nic(db_session, vm, MAC.upper())
    host_approval._link_child_host(db_session, vm)  # pylint: disable=protected-access
    db_session.refresh(vm)
    db_session.refresh(child)
    assert vm.parent_host_id == parent.id and child.child_host_id == vm.id
    assert child.link_proof == proof.PROOF_MAC


# --- the parent's listing -----------------------------------------------------


def test_the_listing_parser_carries_each_vms_macs():
    stdout = (
        "===LXD===\n"
        '[{"name": "c1", "status": "Running", '
        '"config": {"volatile.eth0.hwaddr": "00:16:3e:aa:bb:cc"}, '
        '"state": {"network": {"eth0": {"hwaddr": "00:16:3e:aa:bb:cc"}, '
        '"lo": {"hwaddr": ""}}}}]\n'
        "===KVM===\n Id Name State\n---\n 1 web1 running\n"
        "===KVM_MACS===\nweb1 52:54:00:aa:bb:01\n"
        "===BHYVE===\nNAME DATASTORE LOADER CPU MEMORY VNC AUTO STATE\n"
        "fbsd1 default uefi 1 1G - No Running (12)\n"
        "===BHYVE_MACS===\nfbsd1 58:9c:fc:00:11:22\n"
        "===VMM===\n===WSL===\n"
    )
    rows = {r["child_name"]: r for r in parsers._parse_list_child_hosts_stdout(stdout)}
    assert rows["c1"]["mac_addresses"] == ["00:16:3e:aa:bb:cc", "00:16:3e:aa:bb:cc"]
    assert rows["web1"]["mac_addresses"] == ["52:54:00:aa:bb:01"]
    assert rows["fbsd1"]["mac_addresses"] == ["58:9c:fc:00:11:22"]
