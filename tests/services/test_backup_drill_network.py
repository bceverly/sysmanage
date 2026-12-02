# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A restore drill's own fenced network (ROADMAP 27.2, Bryan 2026-12-02).

The drill VM may reach only the storage host's restate-proxy, the source's
OWN package sources (as its agent reports them) and the SysManage server,
over IPv4 and IPv6.  Changing addresses: the hypervisor's dnsmasq fills the
sets (nftset) when it can, else the tick re-resolves the names; which one
ran is recorded.  A drill that cannot be fenced never runs."""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import json

from backend.api import backups_drills as drills_api
from backend.services import backup_clone as clones
from backend.services import backup_drill as drills
from backend.services import backup_drill_net as drill_net
from backend.services import backup_recovery as recovery
from backend.services import package_sources
from backend.persistence import models
from tests.services.test_backup_clone import (  # noqa: F401  pylint: disable=unused-import
    SEED,
    VM,
    FakeVirt,
    _lab,
    plans,
)
from tests.services.test_backup_recovery import CAROL, _result
from tests.services.test_backup_recovery_pxe import (  # noqa: F401  pylint: disable=unused-import
    SERVER,
    IsolatingVirt,
    _drill,
    engs,
)
from tests.test_backups_api import sent  # noqa: F401  pylint: disable=unused-import


def _seeded(session, s):
    drills.tick(session)
    rec = session.query(models.BackupRecovery).filter_by(kind="drill").one()
    _result(session, s.nas.id, rec.run_id, s.policy, "clone",
            result={"status": "ok", "clone": {"seed": SEED, "vm": VM, "server_url": SERVER}})  # fmt: skip
    session.refresh(rec)
    return rec


def _virt(monkeypatch, engs):
    virt = IsolatingVirt()
    monkeypatch.setattr(clones, "engines", lambda: (engs, virt))
    monkeypatch.setattr(drills.module_loader, "get_module", lambda name: virt)
    return virt


def _addrs(name):
    return f"10.9.9.{len(name) % 200}", f"2001:db8::{len(name)}"


def test_the_drill_may_reach_its_proxy_the_sources_own_sources_and_the_server(
    session, sent, engs, plans, monkeypatch
):
    s = _lab(session)
    virt = _virt(monkeypatch, engs)
    _drill(session, s, engs, monkeypatch)
    view = drills_api.get_drill(str(s.host.id), session)["drill"]
    assert view["network"] is None and view["isolated"] is True
    rec = _seeded(session, s)
    assert len(virt.requests) == 1
    req = virt.requests[0]
    assert req.isolated is True and req.drill_id == rec.id.hex
    assert req.network == "smd-" + rec.id.hex[:12]
    groups = {int(g.split("=")[0]): set(g.split("=")[1].split(",")) for g in req.allow}
    assert set(_addrs("nas.lab")) <= groups[8443]  # the proxy, both families
    assert set(_addrs("archive.ubuntu.com")) <= groups[80]  # the source's own archive
    assert set(_addrs("ppa.example.com")) <= groups[443]  # and its PPA
    assert set(_addrs("sm.lab")) <= groups[8443]  # the server the seed names
    assert set(groups) == {80, 443, 8443}  # nothing else; file: sources need nothing
    assert "80=archive.ubuntu.com" in req.dns
    history = json.loads(session.get(models.BackupRun, rec.run_id).result)[
        "drill_network"
    ]
    assert history["allowed"] == req.allow and history["dns_mode"] == "re-resolve"
    assert req.dns_sets is False  # this hypervisor's dnsmasq has no nftset


def test_with_dnsmasq_nftset_the_networks_dns_fills_the_sets(
    session, sent, engs, plans, monkeypatch
):
    s = _lab(session)
    s.kvm.virtualization_capabilities = json.dumps({"kvm": {"dnsmasq_nftset": True}})
    session.commit()
    virt = _virt(monkeypatch, engs)
    _drill(session, s, engs, monkeypatch)
    rec = _seeded(session, s)
    assert virt.requests[0].dns_sets is True
    history = json.loads(session.get(models.BackupRun, rec.run_id).result)[
        "drill_network"
    ]
    assert history["dns_mode"] == "nftset"
    drills.tick(session)  # no re-resolving: dnsmasq does it
    assert virt.added == []


def test_without_nftset_the_tick_adds_the_addresses_names_have_now(
    session, sent, engs, plans, monkeypatch
):
    s = _lab(session)
    virt = _virt(monkeypatch, engs)
    _drill(session, s, engs, monkeypatch)
    rec = _seeded(session, s)
    drills.tick(session)
    assert virt.added == []  # nothing changed
    monkeypatch.setattr(drill_net, "resolve", lambda host, port: ["91.189.91.200"])
    drills.tick(session)
    assert len(virt.added) == 1
    drill_id, groups = virt.added[0]
    assert drill_id == rec.id.hex and "80=91.189.91.200" in groups
    session.refresh(rec)
    assert "91.189.91.200" in json.dumps(recovery.options(rec)["drill_applied"])
    drills.tick(session)
    assert len(virt.added) == 1  # added once, kept


def test_a_source_that_never_reported_its_package_sources_is_not_guessed(
    session, sent, engs, plans, monkeypatch
):
    s = _lab(session)
    _virt(monkeypatch, engs)
    _drill(session, s, engs, monkeypatch)
    s.host.package_sources = None  # an older agent
    session.commit()
    rec = _seeded(session, s)
    assert rec.state == "failed" and "upgrade its agent" in rec.message and plans == []


def test_a_source_reached_through_an_unknown_scheme_fails_the_drill(
    session, sent, engs, plans, monkeypatch
):
    s = _lab(session)
    _virt(monkeypatch, engs)
    _drill(session, s, engs, monkeypatch)
    s.host.package_sources = json.dumps([{"url": "mirror+file:/etc/apt/m.txt"}])
    session.commit()
    rec = _seeded(session, s)
    assert rec.state == "failed" and "mirror+file" in rec.message


def test_a_drill_whose_names_do_not_resolve_never_runs(
    session, sent, engs, plans, monkeypatch
):
    s = _lab(session)
    s.target.proxy_host = "storage.invalid"
    session.commit()
    _virt(monkeypatch, engs)
    _drill(session, s, engs, monkeypatch)
    rec = _seeded(session, s)
    assert rec.state == "failed" and "open network" in rec.message and plans == []


def test_the_network_and_allow_list_go_with_the_drill_vm(
    session, sent, engs, plans, monkeypatch
):
    s = _lab(session)
    virt = _virt(monkeypatch, engs)
    _drill(session, s, engs, monkeypatch)
    rec = _seeded(session, s)
    recovery.fail(rec, "lab")
    session.commit()
    drills.tick(session)
    assert virt.removed == [rec.id.hex]
    assert plans[-1][1]["action"] == "drill_firewall_remove"


def test_a_named_network_is_an_explicit_choice_and_not_isolated(
    session, sent, engs, plans, monkeypatch
):
    s = _lab(session)
    virt = _virt(monkeypatch, engs)
    _drill(session, s, engs, monkeypatch)
    out = drills_api.put_drill(str(s.host.id), drills_api.DrillBody(
        hypervisor_host_id=str(s.kvm.id), network="lab-net"), session, CAROL)  # fmt: skip
    assert out["drill"]["isolated"] is False
    _seeded(session, s)
    assert virt.requests[0].network == "lab-net"


def test_a_drill_is_never_put_on_an_open_network_by_an_old_engine(
    session, sent, engs, plans, monkeypatch
):
    s = _lab(session)
    monkeypatch.setattr(clones, "engines", lambda: (engs, FakeVirt()))
    _drill(session, s, engs, monkeypatch)
    rec = _seeded(session, s)
    assert rec.state == "failed" and "fence" in rec.message and plans == []


def test_the_agents_report_keeps_the_package_sources(session):
    s = _lab(session)
    assert not package_sources.record(session, s.host.id, {"repositories": []})
    assert s.host.package_sources is None  # an older agent: still unknown
    assert package_sources.record(session, s.host.id, {"package_sources": [
        {"url": "http://us.archive.ubuntu.com/ubuntu", "kind": "apt"}]})  # fmt: skip
    found, refused = package_sources.destinations(s.host)
    assert found == [("us.archive.ubuntu.com", 80)] and refused == []


class BsdVirt:
    """A virtualization engine's pf drill plans (bhyve, vmm)."""

    def __init__(self):
        self.calls = []

    def build_bsd_drill_firewall_add_plan(self, kind, drill_id, groups):
        self.calls.append(("add", kind, drill_id, groups))
        return {"action": "drill_firewall_add"}

    def build_bsd_drill_firewall_remove_plan(self, kind, drill_id):
        self.calls.append(("remove", kind, drill_id))
        return {"action": "drill_firewall_remove"}


def test_a_bsd_drill_is_re_resolved_into_pf_and_torn_down_by_the_bsd_helper(
    session, plans, monkeypatch
):
    s = _lab(session)
    virt = BsdVirt()
    monkeypatch.setattr(drills.module_loader, "get_module", lambda name: virt)
    monkeypatch.setattr(drill_net, "resolve", lambda host, port: ["91.189.91.200"])
    rec = recovery.create(session, recovery.DRILL, s.host, state="probing",
                          requested_by="x", target_host_id=s.kvm.id)  # fmt: skip
    recovery.set_option(rec, drill_network=True, drill_hypervisor="bhyve",
                        drill_dns_mode="re-resolve", drill_dns=["80=archive.ubuntu.com"],
                        drill_applied=["80=91.189.91.81"])  # fmt: skip
    session.commit()
    drills.re_resolve(session, rec)
    assert virt.calls == [("add", "bhyve", rec.id.hex, ["80=91.189.91.200"])]
    drills._remove_allow_list(rec)
    assert virt.calls[-1] == ("remove", "bhyve", rec.id.hex)
    assert plans[-1][0] == str(s.kvm.id)
