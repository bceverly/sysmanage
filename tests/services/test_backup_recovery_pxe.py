# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Recovery at scale, Enterprise (ROADMAP 27.2): rebuilds over PXE, wiping
the old host, fleet rebuilds and restore drills.

The engines are fakes: the provisioning engine's assignment is a plain row,
the backup operations engine's rules are the simplest that pass."""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import json
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest

from backend.api import backups_drills as drills_api
from backend.api import backups_fleet_restore as fleet_api
from backend.api import backups_recovery as rec_api
from backend.persistence import models
from backend.services import backup_clone as clones
from backend.services import backup_drill as drills
from backend.services import backup_drill_net as drill_net
from backend.services import backup_fleet_restore as fleet
from backend.services import backup_jobs as jobs
from backend.services import backup_pxe as pxe
from backend.services import backup_readiness as readiness
from backend.services import backup_recovery as recovery
from backend.services import backup_seed_network as seed_network
from tests.services.test_backup_clone import (  # noqa: F401  pylint: disable=unused-import
    SEED,
    VM,
    FakeOps,
    FakeVirt,
    _lab,
    plans,
)
from tests.services.test_backup_recovery import CAROL, _result, _runs
from tests.services.test_backup_results import _host
from tests.test_backups_api import (  # noqa: F401  pylint: disable=unused-import
    _status,
    sent,
)

MAC = "00:1b:21:aa:bb:cc"
SERVER = "https://sm.lab:8443"


class Ops(FakeOps):
    FLEET_HOSTS_MAX = 1000

    @staticmethod
    def rebuild_refusal(facts):
        if facts.get("keep_identity") and facts.get("alive"):
            return "source_alive"
        for key, code in (("install_source", "no_install_source"), ("mac", "no_machine"),
                          ("mac_free", "mac_assigned"), ("snapshot", "no_snapshot")):  # fmt: skip
            if not facts.get(key):
                return code
        return None

    @staticmethod
    def wipe_refusal(facts):
        for key in ("provisioning", "install_source", "alive", "wired_mac", "mac_free"):
            if not facts.get(key):
                return key
        return None

    @staticmethod
    def check_probes(probes):
        return list(probes or []), None

    @staticmethod
    def drill_interval(days):
        return int(days or 30)

    @staticmethod
    def drill_due(enabled, days, last, now):
        return enabled and (last is None or now - last >= timedelta(days=days))

    @staticmethod
    def drill_name(short, now):
        return f"drill-{short.lower().replace('_', '-')}-{now:%m%d%H%M}"

    @staticmethod
    def drill_verdict(booted, probes, found):
        checks = [{"kind": "boots", "passed": booted}] + [
            dict(
                p,
                passed=any(
                    f.get("ok") for f in found if f.get("port") == p.get("port")
                ),
            )
            for p in probes
        ]
        return {"passed": all(c["passed"] for c in checks), "checks": checks}

    fleet_concurrency = staticmethod(lambda asked: asked or 5)
    fleet_release = staticmethod(
        lambda conc, flight, waiting: min(conc - flight, waiting)
    )
    pick_snapshot = staticmethod(
        lambda snaps, before=None: snaps[0]["name"] if snaps else None
    )


class IsolatingVirt(FakeVirt):
    """A virtualization engine that fences a drill's own network."""

    def __init__(self):
        super().__init__()
        self.removed = []
        self.added = []

    @staticmethod
    def drill_plan_parts(req):
        return [], []

    @staticmethod
    def drill_network_name(drill_id):
        return "smd-" + drill_id[:12]

    def build_drill_firewall_remove_plan(self, drill_id):
        self.removed.append(drill_id)
        return {"action": "drill_firewall_remove", "drill_id": drill_id}

    def build_drill_firewall_add_plan(self, drill_id, groups):
        self.added.append((drill_id, groups))
        return {"action": "drill_firewall_add", "drill_id": drill_id}


SOURCES = json.dumps([{"url": "http://archive.ubuntu.com/ubuntu/", "kind": "apt"},
                      {"url": "https://ppa.example.com/x", "kind": "apt"},
                      {"url": "file:/srv/local", "kind": "apt"}])  # fmt: skip


def fake_resolve(host, _port):
    if host.endswith(".invalid"):
        return []
    return [f"10.9.9.{len(host) % 200}", f"2001:db8::{len(host)}"]


class Prov:
    InstallAssignmentCreate = SimpleNamespace

    class InstallCatalogService:  # pylint: disable=too-few-public-methods
        @staticmethod
        def create_assignment(payload, db, models_):
            row = models_.HostInstallAssignment(
                mac_address=payload.mac_address,
                install_source_id=uuid.UUID(str(payload.install_source_id)),
                finish_template_id=payload.finish_template_id,
                hostname=payload.hostname, state="assigned", params={},
                boot_token="t" * 40,
            )  # fmt: skip
            db.add(row)
            db.commit()
            return {"id": str(row.id)}


@pytest.fixture
def engs(monkeypatch):
    ops, virt, prov = Ops(), IsolatingVirt(), Prov()
    monkeypatch.setattr(clones, "engines", lambda: (ops, virt))
    monkeypatch.setattr(clones, "_enrollment_token", lambda host: "smenr_" + "t" * 30)
    monkeypatch.setattr(pxe, "engines", lambda: (ops, prov))
    monkeypatch.setattr(drills, "engine", lambda: ops)
    monkeypatch.setattr(fleet, "engine", lambda: ops)
    monkeypatch.setattr(drill_net, "resolve", fake_resolve)
    monkeypatch.setattr(drills.module_loader, "get_module",
                        lambda name: virt if name == clones.VIRT_ENGINE
                        else (ops if name == pxe.OPS_ENGINE else prov))  # fmt: skip
    return ops


def _source(session, name="ubuntu-26.04"):
    row = models.InstallSource(
        id=uuid.uuid4(), name=name, os_family="ubuntu", version="26.04",
        arch="x86_64", kernel_path="casper/vmlinuz", install_tree_url="http://m/u",
        template_type="autoinstall", enabled=True, purpose="install",
    )  # fmt: skip
    session.add(row)
    session.commit()
    return row


def _nic(session, host, mac, name="eno1"):
    session.add(models.NetworkInterface(
        id=uuid.uuid4(), host_id=host.id, interface_name=name, mac_address=mac,
        ipv4_address="10.0.0.5", is_up=True, last_updated=jobs.now(),
    ))  # fmt: skip
    session.commit()


def _dead(session, s):
    s.host.last_access = jobs.now() - timedelta(days=2)
    session.commit()


def _rebuild_body(s, source, **over):
    fields = {"snapshot": s.snapshot, "install_source_id": str(source.id), "mac": MAC}
    fields.update(over)
    return rec_api.RebuildBody(**fields)


def test_a_dead_host_is_rebuilt_as_itself_over_pxe(session, sent, engs, plans):
    s = _lab(session)
    _dead(session, s)
    source = _source(session)
    out = rec_api.rebuild_host(str(s.host.id), _rebuild_body(s, source), session, CAROL)
    ((storage, _k, params),) = _runs(sent, "clone")
    assert storage == str(s.nas.id)
    assert params["target"] == "metal" and params["identity"] == "keep"
    assert params["mac"] == MAC and params["enroll"]["reenroll_code"]
    session.refresh(s.host)
    assert s.host.reenroll_code_hash  # the code the first boot takes over with
    _result(session, s.nas.id, out["id"], s.policy, "clone",
            result={"status": "ok", "clone": {"seed": SEED, "vm": None, "target": "metal"}})  # fmt: skip
    rec = session.get(models.BackupRecovery, uuid.UUID(out["recovery_id"]))
    assert rec.state == "waiting_boot" and plans == []  # no VM
    template = session.query(models.ProvisioningTemplate).one()
    # Another machine: it keeps the network its installer gave it.
    assert template.body == seed_network.apply(SEED, True)
    assert (
        json.loads(session.get(models.BackupRun, rec.run_id).parameters)["keep_network"]
        is True
    )
    row = session.get(models.HostInstallAssignment, rec.assignment_id)
    assert row.mac_address == MAC and row.finish_template_id == template.id
    run = session.get(models.BackupRun, rec.run_id)
    assert "reenroll_code" not in run.parameters and "#cloud-config" not in run.result
    # The installer started: no second netboot install at its reboot.
    row.state = "building"
    session.commit()
    recovery.tick(session)
    session.refresh(rec)
    assert rec.state == "installing" and row.state == "installed"
    s.host.reenroll_code_hash = None  # spent by the rebuilt machine
    s.host.last_access = jobs.now() + timedelta(minutes=1)
    session.commit()
    recovery.tick(session)
    session.refresh(rec)
    assert rec.state == "done" and rec.new_host_id == s.host.id
    assert session.query(models.ProvisioningTemplate).count() == 0  # tokens gone


@pytest.mark.asyncio
async def test_a_live_host_is_not_rebuilt_as_itself_on_another_machine(
    session, sent, engs
):
    s = _lab(session)
    s.host.last_access = jobs.now()
    session.commit()
    source = _source(session)
    assert await _status(lambda: rec_api.rebuild_host(
        str(s.host.id), _rebuild_body(s, source), session, CAROL)) == 409  # fmt: skip
    # Onto its own machine it is a reinstall of that machine, and it reboots.
    _nic(session, s.host, MAC)
    out = rec_api.rebuild_host(str(s.host.id), _rebuild_body(s, source), session, CAROL)
    _result(session, s.nas.id, out["id"], s.policy, "clone",
            result={"status": "ok", "clone": {"seed": SEED, "vm": None, "target": "metal"}})  # fmt: skip
    assert [c[0] for c in sent if c[1] == "reboot_system"] == [str(s.host.id)]
    # Its own machine: the snapshot's own network settings come back.
    rec = session.get(models.BackupRecovery, uuid.UUID(out["recovery_id"]))
    assert recovery.options(rec)["keep_network"] is False
    template = session.query(models.ProvisioningTemplate).one()
    assert "--exclude /etc/netplan" not in template.body


def test_the_operator_chooses_whose_network_a_rebuild_keeps(session, sent, engs):
    s = _lab(session)
    s.host.last_access = jobs.now()
    session.commit()
    _nic(session, s.host, MAC)
    source = _source(session)
    out = rec_api.rebuild_host(str(s.host.id), _rebuild_body(s, source, keep_network=True),
                               session, CAROL)  # fmt: skip
    _result(session, s.nas.id, out["id"], s.policy, "clone",
            result={"status": "ok", "clone": {"seed": SEED, "vm": None, "target": "metal"}})  # fmt: skip
    rec = session.get(models.BackupRecovery, uuid.UUID(out["recovery_id"]))
    assert recovery.options(rec)["keep_network"] is True
    body = session.query(models.ProvisioningTemplate).one().body
    assert body == seed_network.apply(SEED, True)
    audit = session.query(models.AuditLog).filter(
        models.AuditLog.description == "Rebuild over PXE started").one()  # fmt: skip
    assert audit.details["keep_network"] is True


@pytest.mark.asyncio
async def test_without_the_engines_nothing_is_rebuilt(session, monkeypatch):
    s = _lab(session)
    monkeypatch.setattr(pxe, "engines", lambda: None)
    assert (
        await _status(lambda: rec_api.rebuild_options(str(s.host.id), session)) == 402
    )
    # The rebuild itself, with a body that would otherwise be accepted
    # (Phase 27 edition audit, 2026-12-03).
    _dead(session, s)
    _nic(session, s.host, MAC)
    body = _rebuild_body(s, _source(session))
    assert (
        await _status(
            lambda: rec_api.rebuild_host(str(s.host.id), body, session, CAROL)
        )
        == 402
    )


def test_a_canceled_rebuild_disarms_the_machine_and_withdraws_the_code(
    session, sent, engs
):
    s = _lab(session)
    _dead(session, s)
    out = rec_api.rebuild_host(str(s.host.id), _rebuild_body(s, _source(session)),
                               session, CAROL)  # fmt: skip
    _result(session, s.nas.id, out["id"], s.policy, "clone",
            result={"status": "ok", "clone": {"seed": SEED, "vm": None, "target": "metal"}})  # fmt: skip
    rec = session.get(models.BackupRecovery, uuid.UUID(out["recovery_id"]))
    rec_api.cancel_recovery(str(rec.id), session, CAROL)
    assert (
        session.get(models.HostInstallAssignment, rec.assignment_id).state
        == "installed"
    )
    session.refresh(s.host)
    assert s.host.reenroll_code_hash is None


def test_the_old_host_is_wiped_over_pxe_once_the_copy_enrolled(
    session, sent, engs, plans
):
    s = _lab(session)
    s.host.last_access = jobs.now()
    _nic(session, s.host, "00:1b:21:00:00:01")
    blank = _source(session, "blank")
    out = rec_api.rebuild_host(str(s.host.id), _rebuild_body(
        s, blank, identity="new", name="web01-new", source_action="wipe",
        wipe_source_id=str(blank.id)), session, CAROL)  # fmt: skip
    rec = session.get(models.BackupRecovery, uuid.UUID(out["recovery_id"]))
    assert rec.kind == "migrate" and rec.source_action == "wipe"
    _result(session, s.nas.id, out["id"], s.policy, "clone",
            result={"status": "ok", "clone": {"seed": SEED, "vm": None, "target": "metal"}})  # fmt: skip
    session.get(models.HostInstallAssignment, rec.assignment_id).state = "building"
    session.commit()
    recovery.tick(session)
    _host(session, fqdn="web01-new.lab")
    s.host.last_access = jobs.now()
    session.commit()
    recovery.tick(session)
    session.refresh(rec)
    assert rec.state == "source_action" and rec.source_state == "rebooting"
    wipe = session.query(models.HostInstallAssignment).filter_by(
        mac_address="00:1b:21:00:00:01").one()  # fmt: skip
    assert wipe.hostname == "web-01-spare"
    assert str(s.host.id) in [c[0] for c in sent if c[1] == "reboot_system"]
    # It came back from its own disk: the wipe is never left armed.
    s.host.boot_time = rec.updated_at + timedelta(minutes=1)
    s.host.last_access = rec.updated_at + timedelta(minutes=2)
    session.commit()
    recovery.tick(session)
    session.refresh(rec)
    assert rec.state == "done" and rec.source_state == "not_wiped"
    assert session.query(models.HostInstallAssignment).filter_by(
        mac_address="00:1b:21:00:00:01").count() == 0  # fmt: skip


def test_a_fleet_rebuild_rebuilds_each_host_on_its_own_machine(session, sent, engs):
    s = _lab(session)
    _dead(session, s)
    _nic(session, s.host, MAC)
    source = _source(session)
    snap = session.query(models.BackupSnapshot).filter_by(name=s.snapshot).one()
    snap.created_at = jobs.now()
    session.commit()
    out = fleet_api.create_fleet_restore(fleet_api.FleetRestoreBody(
        name="rebuild all", host_ids=[str(s.host.id)], mode="rebuild",
        install_source_id=str(source.id)), session, CAROL)  # fmt: skip
    assert out["mode"] == "rebuild"
    (target,) = out["targets"]
    assert target["status"] == "running", target
    ((_storage, _k, params),) = _runs(sent, "clone")
    assert params["mac"] == MAC and params["identity"] == "keep"
    rec = session.query(models.BackupRecovery).one()
    assert rec.fleet_job_id == uuid.UUID(out["id"])
    recovery.fail(rec, "lab")
    session.commit()
    job = session.get(models.BackupFleetRestore, uuid.UUID(out["id"]))
    fleet.advance(session, engs, job)
    assert job.targets[0].status == "failed" and job.status == "completed"


# --- restore drills ----------------------------------------------------------------


def _drill(session, s, engs, monkeypatch):
    destroyed = []
    from backend.api import child_host_crud  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(child_host_crud, "_try_plan_based_deletion",
                        lambda child, host_id: destroyed.append(child.child_name) or True)  # fmt: skip
    s.host.package_sources = SOURCES  # the source's agent reported them
    session.commit()
    drills_api.put_drill(str(s.host.id), drills_api.DrillBody(
        hypervisor_host_id=str(s.kvm.id), interval_days=7,
        probes=[{"kind": "port", "port": 22}]), session, CAROL)  # fmt: skip
    return destroyed


def test_a_drill_clones_probes_records_evidence_and_destroys(
    session, sent, engs, plans, monkeypatch
):
    s = _lab(session)
    destroyed = _drill(session, s, engs, monkeypatch)
    drills.tick(session)
    ((_storage, _k, params),) = _runs(sent, "clone")
    assert params["name"].startswith("drill-web-01-")
    rec = session.query(models.BackupRecovery).filter_by(kind="drill").one()
    _result(session, s.nas.id, rec.run_id, s.policy, "clone",
            result={"status": "ok", "clone": {"seed": SEED, "vm": VM, "server_url": SERVER}})  # fmt: skip
    copy = _host(session, fqdn=params["name"] + ".lab")
    session.get(models.HostChild, rec.child_id).child_host_id = copy.id
    session.commit()
    recovery.tick(session)
    ((probed, _k2, probe),) = _runs(sent, "drill_probe")
    assert probed == str(copy.id) and probe["probes"] == [{"kind": "port", "port": 22}]
    _result(session, copy.id, rec.run_id, s.policy, "drill_probe",
            result={"probes": [{"kind": "port", "port": 22, "ok": True}]})  # fmt: skip
    session.refresh(rec)
    assert rec.state == "done" and json.loads(rec.result)["passed"] is True
    assert destroyed == [params["name"]]
    assert session.get(models.Host, copy.id) is None  # its record goes too
    assert params.get("network") is None  # the drill is isolated by default
    (proof,) = drills.evidence(session, s.policy)
    assert proof["kind"] == "drill" and proof["max_age_days"] == 7
    assert any(
        e["kind"] == "drill" for e in readiness.facts(session, s.policy)["evidence"]
    )
    drills.tick(session)  # not due again for a week
    assert len(_runs(sent, "clone")) == 1


def test_drills_on_one_hypervisor_run_one_at_a_time(
    session, sent, engs, plans, monkeypatch
):
    """Lab, 2026-12-03: each copy may take half the hypervisor's memory, so a
    due drill waits while another runs there and starts on a later tick."""
    s = _lab(session)
    _drill(session, s, engs, monkeypatch)
    other = _host(session, fqdn="other.lab")
    busy = recovery.create(session, recovery.DRILL, other, state=clones.BUILDING,
                           requested_by="x", target_host_id=s.kvm.id)  # fmt: skip
    session.commit()
    drills.tick(session)
    assert not _runs(sent, "clone")
    recovery.fail(busy, "lab")
    session.commit()
    drills.tick(session)
    assert len(_runs(sent, "clone")) == 1


def test_a_drill_whose_check_fails_is_a_failed_drill(
    session, sent, engs, plans, monkeypatch
):
    s = _lab(session)
    destroyed = _drill(session, s, engs, monkeypatch)
    rec = drills_api.run_drill(str(s.host.id), session, CAROL)
    rec = session.get(models.BackupRecovery, uuid.UUID(rec["id"]))
    _result(session, s.nas.id, rec.run_id, s.policy, "clone",
            result={"status": "ok", "clone": {"seed": SEED, "vm": VM, "server_url": SERVER}})  # fmt: skip
    copy = _host(session, fqdn="drillcopy.lab")
    session.get(models.HostChild, rec.child_id).child_host_id = copy.id
    session.commit()
    recovery.tick(session)
    _result(session, copy.id, rec.run_id, s.policy, "drill_probe",
            result={"probes": [{"kind": "port", "port": 22, "ok": False}]})  # fmt: skip
    session.refresh(rec)
    assert rec.state == "failed" and destroyed
    assert drills.evidence(session, s.policy) == []


def test_a_drill_that_never_enrolls_fails_and_is_destroyed(
    session, sent, engs, plans, monkeypatch
):
    s = _lab(session)
    destroyed = _drill(session, s, engs, monkeypatch)
    drills.tick(session)
    rec = session.query(models.BackupRecovery).filter_by(kind="drill").one()
    _result(session, s.nas.id, rec.run_id, s.policy, "clone",
            result={"status": "ok", "clone": {"seed": SEED, "vm": VM, "server_url": SERVER}})  # fmt: skip
    rec.updated_at = jobs.now() - timedelta(hours=clones.BUILD_HOURS + 1)
    session.commit()
    recovery.tick(session)
    drills.tick(session)
    session.refresh(rec)
    assert rec.state == "failed" and destroyed


@pytest.mark.asyncio
async def test_drill_settings_need_both_roles_and_a_hypervisor(session, engs):
    s = _lab(session)
    restorer = SimpleNamespace(id=None, userid="x", has_role=lambda r: False)
    body = drills_api.DrillBody(hypervisor_host_id=str(s.kvm.id))
    assert await _status(lambda: drills_api.put_drill(
        str(s.host.id), body, session, restorer)) == 403  # fmt: skip
    bad = drills_api.DrillBody(hypervisor_host_id=str(s.nas.id))
    assert await _status(lambda: drills_api.put_drill(
        str(s.host.id), bad, session, CAROL)) == 409  # fmt: skip


def test_a_drill_whose_hypervisor_goes_silent_fails_without_waiting_hours(
    session, sent, engs, plans, monkeypatch
):
    """autoupd-lab kernel-panicked mid-install and its drill sat in
    "building" for hours (2026-12-03): a hypervisor not heard from for half
    an hour fails the build now, with the reason."""
    s = _lab(session)
    destroyed = _drill(session, s, engs, monkeypatch)
    drills.tick(session)
    rec = session.query(models.BackupRecovery).filter_by(kind="drill").one()
    _result(session, s.nas.id, rec.run_id, s.policy, "clone",
            result={"status": "ok", "clone": {"seed": SEED, "vm": VM, "server_url": SERVER}})  # fmt: skip
    session.refresh(rec)
    assert rec.state == "building"
    s.kvm.last_access = jobs.now()  # it is answering: the build waits
    rec.updated_at = jobs.now() - timedelta(minutes=45)
    session.commit()
    recovery.tick(session)
    session.refresh(rec)
    assert rec.state == "building"
    s.kvm.last_access = jobs.now() - timedelta(minutes=40)  # it has gone quiet
    session.commit()
    recovery.tick(session)
    drills.tick(session)
    session.refresh(rec)
    assert rec.state == "failed" and "hypervisor stopped answering" in rec.message
    assert destroyed


@pytest.mark.asyncio
async def test_run_now_refuses_while_another_drill_runs_on_the_hypervisor(
    session, sent, engs, plans, monkeypatch
):
    """Two drills started in the same minute on autoupd-lab (2026-12-03): the
    tick waits for a busy hypervisor, and Run drill now must too."""
    s = _lab(session)
    _drill(session, s, engs, monkeypatch)
    other = _host(session, fqdn="other.lab")
    busy = recovery.create(session, recovery.DRILL, other, state=clones.BUILDING,
                           requested_by="x", target_host_id=s.kvm.id)  # fmt: skip
    session.commit()
    assert (
        await _status(lambda: drills_api.run_drill(str(s.host.id), session, CAROL))
        == 409
    )
    assert not _runs(sent, "clone")
    recovery.fail(busy, "lab")
    session.commit()
    rec = drills_api.run_drill(str(s.host.id), session, CAROL)
    assert rec["state"] and len(_runs(sent, "clone")) == 1
