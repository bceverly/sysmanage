# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Clone to a VM with restate's VM as data (ROADMAP 27.2, C5).

The storage host's restate is told the operator's network, memory and vCPUs
(restate 6.0.0.1 job keys); when its VM comes back as data (``spec``:
``vm_spec``) its ``virt_install`` list goes to a virtualization engine that
builds the plan from it, and SysManage's own caps still apply first."""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import json
import uuid
from types import SimpleNamespace

from backend.api import backups_clone as clone_api
from backend.persistence import models
from backend.services import backup_clone as clones
from backend.services import backup_results as results
from tests.services.test_backup_clone import (  # noqa: F401  pylint: disable=unused-import
    ALICE,
    SEED,
    VM,
    FakeOps,
    _body,
    _clones,
    _lab,
    eng,
    plans,
)
from tests.test_backups_api import sent  # noqa: F401  pylint: disable=unused-import

ARGV = ["virt-install", "--name", "web01-copy", "--memory", "2048", "--vcpus", "1",
        "--disk", "size=12,bus=virtio,format=qcow2",
        "--network", "network=default,model=virtio,mac=52:54:00:00:00:01"]  # fmt: skip


class Logged:
    """clones.logger, recorded (the app's logging config may not propagate)."""

    def __init__(self):
        self.text = ""

    def _add(self, msg, *args):
        self.text += (msg % args) + "\n"

    info = warning = error = _add


class SpecOps(FakeOps):
    """The real clone_shape keeps only the five sizes it caps."""

    @staticmethod
    def clone_shape(vm, asked):
        return {
            k: vm[k] for k in ("memory_mib", "vcpus", "disks_gib", "machine", "uefi")
        }


class SpecVirt:
    """An engine whose KvmCloneRequest takes restate's list."""

    CLONE_INSTALL_MINUTES = 120

    class KvmCloneRequest(SimpleNamespace):  # pylint: disable=invalid-name
        model_fields = {"vm_name": None, "virt_install": None}

    def __init__(self):
        self.requests = []

    def build_kvm_clone_plan(self, req):
        self.requests.append(req)
        return {"engine": "virtualization_engine", "action": "create",
                "vm_name": req.vm_name}  # fmt: skip


def _back(session, s, vm, body=None):
    out = clone_api.clone_host(str(s.host.id), body or _body(s), session, ALICE)
    results.record_result(session, str(s.nas.id), {
        "run_id": out["id"], "policy_id": str(s.policy.id), "action": "clone",
        "status": "ok", "exit": 0,
        "result": {"exit": 0, "status": "ok", "clone": {"seed": SEED, "vm": vm}},
    })  # fmt: skip
    session.commit()
    return out


def test_restate_is_told_the_operators_network_memory_and_vcpus(session, sent, eng):
    s = _lab(session)
    clone_api.clone_host(
        str(s.host.id),
        _body(s, memory_mib=2048, vcpus=1, network="bridge:br0"),
        session, ALICE,
    )  # fmt: skip
    (call,) = _clones(sent)
    assert call[2]["vm"] == {"network": "bridge:br0", "memory_mib": 2048, "cpus": 1}


def test_a_drill_does_not_tell_restate_a_network():
    assert clones.vm_choices({"network": "default", "isolated": True, "vcpus": 2}) == {
        "cpus": 2
    }
    assert clones.vm_choices({}) == {}


def test_restates_list_goes_to_an_engine_that_builds_from_it(
    session, sent, monkeypatch, plans
):
    caplog = Logged()
    monkeypatch.setattr(clones, "logger", caplog)
    pair = (SpecOps(), SpecVirt())
    monkeypatch.setattr(clones, "engines", lambda: pair)
    monkeypatch.setattr(clones, "_enrollment_token", lambda hyp: "smenr_" + "t" * 30)
    s = _lab(session)
    vm = dict(VM, spec="vm_spec", virt_install=ARGV,
              networks=[{"network": "default", "model": "virtio", "mac": None}])  # fmt: skip
    _back(session, s, vm)
    req = pair[1].requests[-1]
    assert len(pair[1].requests) == 1
    assert req.virt_install == ARGV and req.memory_mib == VM["memory_mib"]
    assert not hasattr(req, "networks") and not hasattr(req, "spec")
    assert "built from restate's vm_spec virt_install list" in caplog.text


def test_an_older_engine_or_restate_sizes_the_vm_from_the_numbers(
    session, sent, eng, plans, monkeypatch
):
    caplog = Logged()
    monkeypatch.setattr(clones, "logger", caplog)
    monkeypatch.setattr(eng[0], "clone_shape", SpecOps.clone_shape)
    s = _lab(session)
    vm = dict(VM, spec="vm_spec", virt_install=ARGV)
    _back(session, s, vm)
    assert len(eng[1].requests) == 1  # FakeVirt: no virt_install field
    req = eng[1].requests[0]
    assert not hasattr(req, "virt_install")
    assert "sizes it from the numbers alone" in caplog.text
    run = SimpleNamespace(id="r1")
    assert clones._spec_extra(SpecVirt(), run, dict(VM, spec="sheet"), {}) == {}
    assert "build sheet line" in caplog.text


def test_a_mac_restate_got_wrong_is_reported(monkeypatch):
    caplog = Logged()
    monkeypatch.setattr(clones, "logger", caplog)
    run = SimpleNamespace(id="r2")
    vm = dict(VM, spec="vm_spec", virt_install=ARGV,
              networks=[{"network": "default", "mac": "52:54:00:00:00:02"}])  # fmt: skip
    out = clones._spec_extra(SpecVirt(), run, vm, {"mac": "52:54:00:00:00:01"})
    assert out == {"virt_install": ARGV}
    assert "restate's VM has MAC 52:54:00:00:00:02" in caplog.text


def test_the_runs_history_keeps_where_the_vm_came_from(
    session, sent, monkeypatch, plans
):
    pair = (SpecOps(), SpecVirt())
    monkeypatch.setattr(clones, "engines", lambda: pair)
    monkeypatch.setattr(clones, "_enrollment_token", lambda hyp: "smenr_" + "t" * 30)
    s = _lab(session)
    out = _back(session, s, dict(VM, spec="vm_spec", virt_install=ARGV))
    run = session.get(models.BackupRun, uuid.UUID(out["id"]))
    kept = json.loads(run.result)["clone"]
    assert kept["vm"]["spec"] == "vm_spec" and "seed" not in kept
