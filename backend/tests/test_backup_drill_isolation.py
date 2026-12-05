# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Restore drills run isolated by default (ROADMAP 27.2, 2026-12-02).

No network named is the hypervisor's isolated drill network; a named one is
the operator's explicit choice and the drill says it is not isolated.  An
engine that cannot isolate a drill never puts it on a shared network.
"""

from types import SimpleNamespace

from backend.services import backup_clone as clones
from backend.services import backup_drill as drills


def _row(network):
    return SimpleNamespace(enabled=True, interval_days=7, hypervisor_host_id=None,
                           network=network, probes="[]", last_started_at=None)  # fmt: skip


def test_no_network_named_is_the_isolated_drill_network():
    view = drills.policy_view(_row(None))
    assert view["network"] is None and view["isolated"] is True


def test_a_named_network_is_not_isolated():
    view = drills.policy_view(_row("lab-net"))
    assert view["network"] == "lab-net" and view["isolated"] is False


def test_an_engine_that_cannot_isolate_makes_no_vm(monkeypatch):
    failed = []
    rec = SimpleNamespace(id="r1", state=clones.SEEDING)
    run = SimpleNamespace(
        id="run1", status="ok", message=None, parameters=None, result=None
    )
    params = {"name": "drill-x", "mac": "52:54:00:00:00:01", "isolated": True,
              "hypervisor_host_id": None, "source_host_id": None}  # fmt: skip
    virt = SimpleNamespace(build_kvm_clone_plan=lambda req: failed.append("planned"))
    monkeypatch.setattr(clones, "_params", lambda r: params)
    monkeypatch.setattr(clones.recovery, "by_run", lambda db, run_id: rec)
    monkeypatch.setattr(clones.recovery, "fail", lambda r, why: failed.append(why))
    monkeypatch.setattr(clones, "engines", lambda: (
        SimpleNamespace(clone_shape=lambda vm, p: {"memory_mib": 1024, "vcpus": 1,
                                                    "disks_gib": [4], "machine": "q35",
                                                    "uefi": False}), virt))  # fmt: skip
    db = SimpleNamespace(get=lambda model, key: SimpleNamespace(id=key, fqdn="h"))
    clones.after_clone(
        db, run, None, {"clone": {"seed": "#cloud-config\n", "vm": {"x": 1}}}
    )
    assert failed and "fence" in failed[0] and "planned" not in failed
