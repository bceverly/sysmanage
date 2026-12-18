# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Clone a host's snapshot to a virtual machine (ROADMAP 27.2, Enterprise).

The storage host gets a ``clone`` run (a grant for one restore of one
snapshot, the build sheet and the seed); the seed becomes the hypervisor's
plan and the copy a child host that enrolls as a NEW host.  The engines are
fakes here (their own tests cover their rules)."""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import json
import uuid
from types import SimpleNamespace

import pytest

from backend.api import backups_clone as clone_api
from backend.api import backups_four_eyes as eyes_api
from backend.persistence import models
from backend.security.roles import SecurityRoles
from backend.services import backup_clone as clones
from backend.services import backup_four_eyes as four_eyes
from backend.services import backup_results as results
from backend.services import backup_seed_network as seed_network
from tests.services.test_backup_results import _host, _setup
from tests.test_backups_api import (  # noqa: F401  pylint: disable=unused-import
    _status,
    _unsigned_snapshot,
    sent,
)


def _person(userid, *roles):
    return SimpleNamespace(
        id=uuid.uuid4(), userid=userid, has_role=lambda r: r in roles
    )


ROLES = (SecurityRoles.RESTORE_FILES, SecurityRoles.CREATE_CHILD_HOST)
ALICE = _person("alice@example.com", *ROLES)
BOB = _person("bob@example.com", *ROLES)
# A seed as restate's autoinstall writes it for one copy: the installer's
# restore leaves the copy's /etc/netplan alone (``--as`` and that exclude).
SEED = (
    "#cloud-config\nautoinstall:\n  version: 1\n  late-commands:\n"
    '    - "r=; for p in /target/usr/sbin/restate; do [ -x \\"$p\\" ] && r=$p '
    '&& break; done; if [ -n \\"$r\\" ]; then \\"$r\\" restore --root /target '
    "--exclude /etc/fstab --exclude /etc/crypttab --allow-unverified --as "
    '\\"$c\\" --exclude /etc/netplan /run/restate/image || [ \\"$?\\" -eq 3 ]; '
    'else exit 1; fi"\n'
)
VM = {
    "memory_mib": 4096,
    "vcpus": 2,
    "disks_gib": [12],
    "machine": "q35",
    "uefi": False,
}


class FakeOps:
    def __init__(self):
        self.facts = None

    def clone_refusal(self, facts):
        self.facts = facts
        for key, code in (("ubuntu", "not_ubuntu"), ("proxy", "no_proxy"),
                          ("storage_ready", "storage_restate"), ("snapshot", "no_snapshot"),
                          ("hypervisor", "no_hypervisor"), ("name_free", "name_taken")):  # fmt: skip
            if not facts.get(key):
                return code
        return "escrow_keyed" if facts.get("escrow_keyed") else None

    @staticmethod
    def clone_shape(vm, asked):
        return dict(vm, memory_mib=asked.get("memory_mib") or vm["memory_mib"])


class FakeVirt:
    CLONE_INSTALL_MINUTES = 120

    def __init__(self):
        self.requests = []

    def KvmCloneRequest(self, **fields):  # pylint: disable=invalid-name
        return SimpleNamespace(**fields)

    def build_kvm_clone_plan(self, req):
        self.requests.append(req)
        return {
            "engine": "virtualization_engine",
            "action": "create",
            "vm_name": req.vm_name,
        }


@pytest.fixture
def eng(monkeypatch):
    pair = (FakeOps(), FakeVirt())
    monkeypatch.setattr(clones, "engines", lambda: pair)
    monkeypatch.setattr(clones, "_enrollment_token", lambda hyp: "smenr_" + "t" * 30)
    return pair


@pytest.fixture
def plans(monkeypatch):
    from backend.services import (
        proplus_dispatch,
    )  # pylint: disable=import-outside-toplevel

    queued = []
    monkeypatch.setattr(proplus_dispatch, "enqueue_apply_plan",
                        lambda host_id, plan, timeout=300, db=None: queued.append((host_id, plan))
                        or "msg-1")  # fmt: skip
    monkeypatch.setattr(proplus_dispatch, "register_child_host_correlation",
                        lambda *a: queued.append(("correlation",) + a[:4]))  # fmt: skip
    return queued


def _lab(session):
    s = _setup(session)
    s.host.platform, s.host.platform_release = "Linux", "Ubuntu 26.04"
    s.target.transport, s.target.proxy_host, s.target.proxy_port = (
        "proxy",
        "nas.lab",
        8443,
    )
    s.target.proxy_pin_sha256 = "a" * 64
    s.policy.storage_abilities = json.dumps(["clone_vm"])
    s.kvm = _host(session, fqdn="kvm.lab", is_agent_privileged=True,
                  virtualization_types=json.dumps(["kvm", "lxd"]))  # fmt: skip
    s.snapshot = _unsigned_snapshot(session, s)
    session.commit()
    return s


def _body(s, **over):
    # The lab's snapshot is not signed: acknowledged, as a restore must.
    fields = {"snapshot": s.snapshot, "hypervisor_host_id": str(s.kvm.id),
              "name": "web01-copy", "acknowledge_unsigned": True}  # fmt: skip
    fields.update(over)
    return clone_api.CloneBody(**fields)


def _clones(sent):
    return [c for c in sent if c[1] == "backup_run" and c[2].get("action") == "clone"]


def test_the_dialog_offers_snapshots_hypervisors_and_a_new_name(session, eng):
    s = _lab(session)
    out = clone_api.clone_options(str(s.host.id), session)
    assert out["available"] is True and out["snapshots"] == [s.snapshot]
    assert out["hypervisors"] == [{"id": str(s.kvm.id), "fqdn": "kvm.lab"}]
    assert out["defaults"]["name"] == "web-01-clone"
    assert out["defaults"]["iso_url"].endswith(
        "/26.04/ubuntu-26.04-live-server-amd64.iso"
    )


def test_a_clone_goes_to_the_storage_host_with_a_grant_of_its_own(session, sent, eng):
    s = _lab(session)
    out = clone_api.clone_host(
        str(s.host.id), _body(s, memory_mib=8192), session, ALICE
    )
    ((host_id, _kind, params),) = _clones(sent)
    assert host_id == str(s.nas.id)  # the storage host, never the source
    assert params["run_id"] == out["id"]
    assert params["proxy"]["url"] == f"https://nas.lab:8443/v1/clone-{out['id']}"
    assert params["proxy"]["pin_sha256"] == "a" * 64
    assert (
        params["mac"].startswith("52:54:00:") and params["mac"] != "52:54:00:00:00:00"
    )
    assert params["enroll"]["enrollment_token"].startswith("smenr_")
    uuid.UUID(params["enroll"]["auto_approve_token"])
    run = session.get(models.BackupRun, uuid.UUID(out["id"]))
    kept = json.loads(run.parameters)
    assert kept["hypervisor_host_id"] == str(s.kvm.id) and kept["memory_mib"] == 8192


@pytest.mark.asyncio
async def test_what_cannot_be_cloned_is_refused_before_anything_is_sent(
    session, sent, eng
):
    s = _lab(session)
    s.target.transport = "nfs"
    session.commit()
    assert await _status(lambda: clone_api.clone_host(str(s.host.id), _body(s),
                                                      session, ALICE)) == 409  # fmt: skip
    s.target.transport = "proxy"
    session.commit()
    for bad in ({"snapshot": "1999-01-01T000000Z"}, {"name": "kvm"},
                {"hypervisor_host_id": str(s.nas.id)}):  # fmt: skip
        assert await _status(lambda b=bad: clone_api.clone_host(
            str(s.host.id), _body(s, **b), session, ALICE)) == 409  # fmt: skip
    assert _clones(sent) == []
    nobody = _person("eve@example.com", SecurityRoles.RESTORE_FILES)
    assert await _status(lambda: clone_api.clone_host(str(s.host.id), _body(s),
                                                      session, nobody)) == 403  # fmt: skip


@pytest.mark.asyncio
async def test_an_unsigned_snapshot_needs_an_acknowledgment(session, sent, eng):
    """28.2 review: a clone took a snapshot that is not signed without asking,
    where a restore and a restore onto another host refuse it unless told."""
    s = _lab(session)
    assert await _status(lambda: clone_api.clone_host(
        str(s.host.id), _body(s, acknowledge_unsigned=False), session, ALICE)) == 409  # fmt: skip
    assert _clones(sent) == []
    clone_api.clone_host(str(s.host.id), _body(s), session, ALICE)
    assert len(_clones(sent)) == 1


def test_a_signed_snapshot_needs_no_acknowledgment(session, sent, eng):
    s = _lab(session)
    row = session.query(models.BackupSnapshot).filter_by(name=s.snapshot).one()
    row.signed = True
    session.commit()
    clone_api.clone_host(
        str(s.host.id), _body(s, acknowledge_unsigned=False), session, ALICE
    )
    assert len(_clones(sent)) == 1


@pytest.mark.asyncio
async def test_without_the_engines_nothing_is_cloned(session, monkeypatch):
    s = _lab(session)
    monkeypatch.setattr(clones, "engines", lambda: None)
    assert (
        await _status(lambda: clone_api.clone_options(str(s.host.id), session)) == 402
    )


def test_a_clone_waits_for_a_second_person_when_four_eyes_is_on(
    session, sent, eng, monkeypatch
):
    s = _lab(session)
    monkeypatch.setattr(four_eyes, "engine",
                        lambda: SimpleNamespace(restore_needs_approval=lambda *a: True,
                                                needs_approval=lambda k, on, f: on,
                                                approval_refusal=lambda r, a, c, n: None
                                                if a != r["requested_by"] else "own_request"))  # fmt: skip
    monkeypatch.setattr(four_eyes, "enabled", lambda: True)
    held = clone_api.clone_host(str(s.host.id), _body(s), session, ALICE)
    assert held["status"] == four_eyes.AWAITING and held["kind"] == "clone"
    assert _clones(sent) == []
    out = eyes_api.approve_restore(held["request_id"], session, BOB)
    assert len(_clones(sent)) == 1
    run = session.get(models.BackupRun, uuid.UUID(out["id"]))
    assert json.loads(run.parameters)["approved_by"] == BOB.userid


def _seed_back(session, s, sent, status="ok", clone=True):
    out = clone_api.clone_host(str(s.host.id), _body(s), session, ALICE)
    run = session.get(models.BackupRun, uuid.UUID(out["id"]))
    result = {"exit": 0, "status": status}
    if clone:
        result["clone"] = {"seed": SEED, "vm": VM}
    results.record_result(session, str(s.nas.id), {
        "run_id": out["id"], "policy_id": str(s.policy.id), "action": "clone",
        "status": status, "exit": 0 if status == "ok" else 2, "result": result,
    })  # fmt: skip
    session.commit()
    return session.get(models.BackupRun, run.id)


def test_the_seed_becomes_the_hypervisors_plan_and_a_child_host(
    session, sent, eng, plans
):
    s = _lab(session)
    run = _seed_back(session, s, sent)
    host_id, plan = plans[0]
    assert host_id == str(s.kvm.id) and plan["vm_name"] == "web01-copy"
    (req,) = eng[1].requests
    # The copy keeps the network its installer gave it (the default).
    assert (
        req.seed == seed_network.apply(SEED, True)
        and "--exclude /etc/systemd/network" in req.seed
    )
    assert req.disks_gib == [12] and req.mac.startswith("52:54:00:")
    assert req.iso_url.endswith("ubuntu-26.04-live-server-amd64.iso")
    child = session.query(models.HostChild).filter_by(child_name="web01-copy").one()
    assert child.parent_host_id == s.kvm.id and child.status == "creating"
    assert (
        child.auto_approve_token == _clones(sent)[0][2]["enroll"]["auto_approve_token"]
    )
    # The seed and the tokens never stay in the run's history.
    assert "seed" not in run.result and "#cloud-config" not in run.result
    assert "enroll" not in json.loads(run.parameters)
    assert plans[1][0] == "correlation" and plans[1][2] == str(child.id)


def test_a_clone_with_no_seed_makes_no_vm(session, sent, eng, plans):
    s = _lab(session)
    _seed_back(session, s, sent, status="failed", clone=False)
    assert plans == []
    assert (
        session.query(models.HostChild).filter_by(child_name="web01-copy").count() == 0
    )


def test_the_copy_is_sized_to_what_the_hypervisor_can_give():
    """Lab, 2026-12-03: a copy as big as its hypervisor's memory had its
    installer OOM-killed.  The hypervisor's sizes go to an engine that takes
    them; an older engine is called as it always was."""
    seen = []

    class NewOps:
        @staticmethod
        def clone_shape(vm, asked, hypervisor=None):
            seen.append(hypervisor)
            return dict(vm)

    hypervisor = SimpleNamespace(memory_total_mb=7934, cpu_threads=None, cpu_cores=4)
    vm = {"memory_mib": 7934, "disks_gib": [10]}
    assert (
        clones._shape(NewOps(), vm, {}, hypervisor) == vm
    )  # pylint: disable=protected-access
    assert seen == [{"memory_mib": 7934, "cpus": 4}]
    clones._shape(NewOps(), vm, {}, None)  # pylint: disable=protected-access
    assert seen[-1] is None
    # An engine built before clone_shape took the hypervisor.
    assert (
        clones._shape(FakeOps(), vm, {}, hypervisor)["memory_mib"] == 7934
    )  # pylint: disable=protected-access
