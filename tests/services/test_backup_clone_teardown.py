# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A clone (or drill) canceled or failed once its VM was being made takes
down what its plan made -- only a VM carrying its own tag (ROADMAP 27.2,
lab 2026-12-04: a canceled drill's VM and sandbox were left running)."""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import uuid
from types import SimpleNamespace

import pytest

from backend.persistence import models
from backend.services import backup_clone as clones
from backend.services import backup_clone_teardown as teardown
from backend.services import backup_recovery as recovery
from backend.services import child_host_result_handlers as child_results
from tests.services.test_backup_clone import (  # noqa: F401  pylint: disable=unused-import
    FakeOps,
    FakeVirt,
    _lab,
    _seed_back,
    plans,
)
from tests.test_backups_api import sent  # noqa: F401  pylint: disable=unused-import


class _TaggedRequest(SimpleNamespace):
    model_fields = {"owner": None}


class TaggingVirt(FakeVirt):
    """An engine whose VMs carry their recovery's tag."""

    CLONE_RETRY_MINUTES = 30
    KvmCloneRequest = _TaggedRequest

    def __init__(self):
        super().__init__()
        self.teardowns = []

    def build_kvm_clone_teardown_plan(self, name, owner, disks):
        self.teardowns.append((name, owner, disks))
        return {"action": "clone_teardown", "vm_name": name, "express": True}

    @staticmethod
    def build_drill_firewall_remove_plan(drill_id):
        return {"action": "drill_firewall_remove", "drill": drill_id}


@pytest.fixture
def tagged(monkeypatch):
    pair = (FakeOps(), TaggingVirt())
    monkeypatch.setattr(clones, "engines", lambda: pair)
    monkeypatch.setattr(teardown, "_virt", lambda: pair[1])
    monkeypatch.setattr(clones, "_enrollment_token", lambda hyp: None)
    return pair


@pytest.fixture
def untagged(monkeypatch):
    pair = (FakeOps(), FakeVirt())
    monkeypatch.setattr(clones, "engines", lambda: pair)
    monkeypatch.setattr(teardown, "_virt", lambda: pair[1])
    monkeypatch.setattr(clones, "_enrollment_token", lambda hyp: None)
    return pair


def _building(session, sent, s):
    run = _seed_back(session, s, sent)
    rec = recovery.by_run(session, run.id)
    assert rec.state == clones.BUILDING
    return rec


def _children(session):
    return session.query(models.HostChild).filter_by(child_name="web01-copy").count()


def test_the_vm_carries_its_recoverys_tag(session, sent, tagged, plans):
    s = _lab(session)
    rec = _building(session, sent, s)
    (req,) = tagged[1].requests
    assert req.owner == uuid.UUID(str(rec.id)).hex
    opts = recovery.options(rec)
    assert opts["vm_owner"] == req.owner and opts["vm_disks"] == 1


def test_a_canceled_build_takes_its_vm_down_at_once(session, sent, tagged, plans):
    s = _lab(session)
    rec = _building(session, sent, s)
    assert recovery.cancel(session, rec, "alice@example.com")
    assert rec.state == recovery.CANCELED
    host_id, plan = plans[-1]
    assert host_id == str(s.kvm.id) and plan["action"] == "clone_teardown"
    assert plan["express"] is True
    assert tagged[1].teardowns == [("web01-copy", uuid.UUID(str(rec.id)).hex, 1)]
    assert _children(session) == 0 and recovery.options(rec)["destroyed"] is True
    # Done once: a second pass sends nothing more.
    assert teardown.teardown(session, rec) is True and len(tagged[1].teardowns) == 1


def test_a_failed_install_fails_the_clone_with_its_reason_and_takes_it_down(
    session, sent, tagged, plans
):
    s = _lab(session)
    rec = _building(session, sent, s)
    child = session.get(models.HostChild, rec.child_id)
    reason = ("the installer of web01-copy failed before the restore began: "
              "netplan apply exited 1")  # fmt: skip
    child_results._apply_child_host_create_result(child, {
        "status": "failed", "error": None, "stderr": "", "commands": [
            {"success": True, "stderr": ""},
            {"success": False, "stderr": reason, "description": "install"}]})  # fmt: skip
    assert child.error_message == reason  # the failed step's, not the first's
    session.commit()
    recovery.tick(session)
    rec = session.get(models.BackupRecovery, rec.id)
    assert rec.state == recovery.FAILED and rec.message == reason
    assert plans[-1][1]["action"] == "clone_teardown"


def test_a_vm_without_the_tag_is_never_torn_down(session, sent, untagged, plans):
    s = _lab(session)
    rec = _building(session, sent, s)
    sent_before = len(plans)
    recovery.cancel(session, rec, "alice@example.com")
    assert len(plans) == sent_before and _children(session) == 1


def test_canceled_while_seeding_makes_no_vm(session, sent, tagged, plans, monkeypatch):
    s = _lab(session)
    real = recovery.by_run

    def _canceled(db, run_id):
        rec = real(db, run_id)
        if rec is not None and rec.state == clones.SEEDING:
            recovery.cancel(db, rec, "alice@example.com")
        return rec

    monkeypatch.setattr(recovery, "by_run", _canceled)
    _seed_back(session, s, sent)
    assert plans == [] and _children(session) == 0 and tagged[1].requests == []


def test_a_drills_sandbox_goes_with_its_vm(session, sent, tagged, plans):
    s = _lab(session)
    rec = _building(session, sent, s)
    rec.kind = recovery.DRILL
    recovery.set_option(rec, drill_network=True, drill_hypervisor="kvm")
    assert teardown.teardown(session, rec)
    actions = [plan.get("action") for _host, plan in plans[-2:]]
    assert actions == ["clone_teardown", "drill_firewall_remove"]
    assert plans[-1][1]["express"] is True
    assert plans[-1][1]["drill"] == uuid.UUID(str(rec.id)).hex
