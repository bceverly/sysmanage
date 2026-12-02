# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Recovery at scale (ROADMAP 27.2): a host's backup running somewhere else.

* a whole-host restore onto another enrolled host (Community): the storage
  host's one-restore grant, the target's restore ``as`` itself, its reboot,
  and only then the source shut down;
* a clone whose source is shut down once the copy has enrolled;
* four-eyes holds each kind.
The engines are fakes; their own tests cover their rules."""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import hashlib
import json
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest

from backend.api import backups_clone as clone_api
from backend.api import backups_four_eyes as eyes_api
from backend.api import backups_recovery as rec_api
from backend.persistence import models
from backend.security.roles import SecurityRoles
from backend.services import backup_four_eyes as four_eyes
from backend.services import backup_jobs as jobs
from backend.services import backup_recovery as recovery
from backend.services import backup_results as results
from tests.services.test_backup_clone import (  # noqa: F401  pylint: disable=unused-import
    ALICE,
    BOB,
    SEED,
    VM,
    _body,
    _lab,
    eng,
    plans,
)
from tests.services.test_backup_results import _host
from tests.test_backups_api import (  # noqa: F401  pylint: disable=unused-import
    _status,
    sent,
)


def _person(userid, *roles):
    return SimpleNamespace(
        id=uuid.uuid4(), userid=userid, has_role=lambda r: r in roles
    )


ALL = (SecurityRoles.RESTORE_FILES, SecurityRoles.CREATE_CHILD_HOST,
       SecurityRoles.SHUTDOWN_HOST, SecurityRoles.REBOOT_HOST,
       SecurityRoles.MANAGE_BACKUPS)  # fmt: skip
CAROL = _person("carol@example.com", *ALL)
DAVE = _person("dave@example.com", *ALL)


def _replacement(session, s, **extra):
    s.host.platform, s.host.platform_release = "Linux", "Ubuntu 26.04"
    fields = {"fqdn": "web02.lab", "is_agent_privileged": True, "platform": "Linux",
              "platform_release": "Ubuntu 26.04"}  # fmt: skip
    fields.update(extra)
    s.onto = _host(session, **fields)
    session.commit()
    return s.onto


def _to_body(s, **over):
    fields = {"snapshot": s.snapshot, "target_host_id": str(s.onto.id),
              "acknowledge_unsigned": True, "acknowledge_overwrite": True,
              "source_action": "shutdown"}  # fmt: skip
    fields.update(over)
    return rec_api.RestoreToBody(**fields)


def _runs(sent, action):
    return [c for c in sent if c[1] == "backup_run" and c[2].get("action") == action]


def _result(session, host_id, run_id, policy, action, status="ok", result=None):
    results.record_result(session, str(host_id), {
        "run_id": str(run_id), "policy_id": str(policy.id), "action": action,
        "status": status, "exit": 0 if status == "ok" else 2,
        "result": result or {"status": status},
    })  # fmt: skip
    session.commit()


def test_the_dialog_offers_hosts_of_the_same_distribution(session, eng):
    s = _lab(session)
    _replacement(session, s)
    _host(session, fqdn="rhel.lab", is_agent_privileged=True, platform="Linux",
          platform_release="Rocky 9.6")  # fmt: skip
    out = rec_api.restore_to_options(str(s.host.id), session)
    assert out["available"] is True and out["snapshots"] == [s.snapshot]
    assert [t["fqdn"] for t in out["targets"]] == ["web02.lab"]
    assert out["source"]["fqdn"] == s.host.fqdn


def test_a_restore_onto_another_host_goes_through_a_grant_then_reboots(
    session, sent, eng
):
    s = _lab(session)
    onto = _replacement(session, s)
    out = rec_api.restore_to(str(s.host.id), _to_body(s), session, CAROL)
    ((storage_id, _kind, grant),) = _runs(sent, "transfer_grant")
    assert storage_id == str(s.nas.id) and grant["snapshot"] == s.snapshot
    rec = session.get(models.BackupRecovery, uuid.UUID(out["recovery_id"]))
    token = recovery.options(rec)["token"]
    assert grant["token_sha256"] == hashlib.sha256(token.encode()).hexdigest()
    assert token not in json.dumps(grant)
    # The grant is written: the target restores through it, as itself.
    _result(session, s.nas.id, out["id"], s.policy, "transfer_grant")
    ((onto_id, _k, params),) = _runs(sent, "transfer")
    assert onto_id == str(onto.id) and params["as"] == "web02"
    assert params["token"] == token
    assert params["proxy"]["url"] == f"https://nas.lab:8443/v1/xfer-{out['id']}"
    session.refresh(rec)
    assert rec.state == "restoring" and "token" not in recovery.options(rec)
    assert not [c for c in sent if c[1] == "shutdown_system"]  # source untouched
    _result(session, onto.id, rec.run_id, s.policy, "transfer")
    run = session.get(models.BackupRun, rec.run_id)
    assert token not in run.parameters  # never kept in the history
    assert [c[0] for c in sent if c[1] == "reboot_system"] == [str(onto.id)]
    session.refresh(rec)
    assert rec.state == "rebooting"
    # Still the old boot: nothing happens to the source yet.
    recovery.tick(session)
    assert not [c for c in sent if c[1] == "shutdown_system"]
    onto.boot_time = rec.updated_at + timedelta(minutes=2)
    onto.last_access = rec.updated_at + timedelta(minutes=3)
    session.commit()
    recovery.tick(session)
    session.refresh(rec)
    assert rec.state == "done" and rec.source_state == "sent"
    assert [c[0] for c in sent if c[1] == "shutdown_system"] == [str(s.host.id)]


def test_a_failed_restore_leaves_the_source_alone(session, sent, eng):
    s = _lab(session)
    onto = _replacement(session, s)
    out = rec_api.restore_to(str(s.host.id), _to_body(s), session, CAROL)
    _result(session, s.nas.id, out["id"], s.policy, "transfer_grant")
    rec = session.get(models.BackupRecovery, uuid.UUID(out["recovery_id"]))
    _result(session, onto.id, rec.run_id, s.policy, "transfer", status="failed")
    session.refresh(rec)
    assert rec.state == "failed"
    assert not [c for c in sent if c[1] in ("shutdown_system", "reboot_system")]


@pytest.mark.asyncio
async def test_what_cannot_be_restored_elsewhere_is_refused(session, sent, eng):
    s = _lab(session)
    _replacement(session, s)
    host = str(s.host.id)
    for bad in ({"acknowledge_unsigned": False}, {"acknowledge_overwrite": False},
                {"target_host_id": str(s.host.id)}, {"target_host_id": str(s.nas.id)}):  # fmt: skip
        assert await _status(lambda b=bad: rec_api.restore_to(
            host, _to_body(s, **b), session, CAROL)) == 409  # fmt: skip
    restorer = _person("eve@example.com", SecurityRoles.RESTORE_FILES,
                       SecurityRoles.REBOOT_HOST)  # fmt: skip
    assert (
        await _status(lambda: rec_api.restore_to(host, _to_body(s), session, restorer))
        == 403
    )  # shutting down needs the role
    s.target.transport = "nfs"
    session.commit()
    assert await _status(lambda: rec_api.restore_to(
        host, _to_body(s), session, CAROL)) == 409  # fmt: skip
    assert _runs(sent, "transfer_grant") == []


def _four_eyes_on(monkeypatch):
    monkeypatch.setattr(four_eyes, "engine",
                        lambda: SimpleNamespace(restore_needs_approval=lambda *a: True,
                                                needs_approval=lambda k, on, f: on,
                                                approval_refusal=lambda r, a, c, n: None
                                                if a != r["requested_by"] else "own_request"))  # fmt: skip
    monkeypatch.setattr(four_eyes, "enabled", lambda: True)


def test_a_restore_onto_another_host_waits_for_a_second_person(
    session, sent, eng, monkeypatch
):
    s = _lab(session)
    _replacement(session, s)
    _four_eyes_on(monkeypatch)
    held = rec_api.restore_to(str(s.host.id), _to_body(s), session, CAROL)
    assert held["status"] == four_eyes.AWAITING and held["kind"] == "restore_to"
    assert _runs(sent, "transfer_grant") == []
    out = eyes_api.approve_restore(held["request_id"], session, DAVE)
    assert len(_runs(sent, "transfer_grant")) == 1
    rec = session.get(models.BackupRecovery, uuid.UUID(out["recovery_id"]))
    assert rec.approved_by == DAVE.userid


def _cloned(session, s, sent, body):
    out = clone_api.clone_host(str(s.host.id), body, session, CAROL)
    _result(session, s.nas.id, out["id"], s.policy, "clone",
            result={"status": "ok", "clone": {"seed": SEED, "vm": VM}})  # fmt: skip
    return recovery.by_run(session, uuid.UUID(out["id"]))


def test_a_clone_shuts_the_source_down_only_once_the_copy_has_enrolled(
    session, sent, eng, plans
):
    s = _lab(session)
    rec = _cloned(session, s, sent, _body(s, source_action="shutdown"))
    assert rec.state == "building" and rec.child_id is not None
    recovery.tick(session)
    assert not [c for c in sent if c[1] == "shutdown_system"]
    copy = _host(session, fqdn="web01-copy.lab")
    child = session.get(models.HostChild, rec.child_id)
    child.child_host_id = copy.id
    session.commit()
    recovery.tick(session)
    session.refresh(rec)
    assert rec.state == "done" and rec.new_host_id == copy.id
    assert [c[0] for c in sent if c[1] == "shutdown_system"] == [str(s.host.id)]


def test_a_failed_clone_is_a_failed_recovery(session, sent, eng, plans):
    s = _lab(session)
    out = clone_api.clone_host(str(s.host.id), _body(s), session, CAROL)
    _result(session, s.nas.id, out["id"], s.policy, "clone", status="failed")
    rec = recovery.by_run(session, uuid.UUID(out["id"]))
    assert rec.state == "failed"


def test_a_migration_captures_first_then_clones_that_snapshot(
    session, sent, eng, plans
):
    s = _lab(session)
    out = clone_api.clone_host(
        str(s.host.id), _body(s, fresh_capture=True), session, CAROL
    )
    rec = session.get(models.BackupRecovery, uuid.UUID(out["recovery_id"]))
    assert rec.kind == "migrate" and rec.state == "capturing"
    assert s.policy.capture_requested_at is not None
    capture = models.BackupRun(
        id=uuid.uuid4(), policy_id=s.policy.id, host_id=s.host.id, action="capture",
        status="ok", queued_at=jobs.now(), snapshot=s.snapshot, requested_by="x",
    )  # fmt: skip
    session.add(capture)
    session.commit()
    recovery.tick(session)
    session.refresh(rec)
    assert rec.state == "seeding" and rec.snapshot == s.snapshot
    assert len(_runs(sent, "clone")) == 1


@pytest.mark.asyncio
async def test_shutting_the_source_down_needs_its_role(session, sent, eng):
    s = _lab(session)
    assert await _status(lambda: clone_api.clone_host(
        str(s.host.id), _body(s, source_action="shutdown"), session, ALICE)) == 403  # fmt: skip
    # Wiping it is Enterprise: refused here, where no provisioning engine is.
    assert await _status(lambda: clone_api.clone_host(
        str(s.host.id), _body(s, source_action="wipe"), session, CAROL)) == 409  # fmt: skip


def test_recoveries_are_listed_and_can_be_canceled(session, sent, eng):
    s = _lab(session)
    _replacement(session, s)
    out = rec_api.restore_to(str(s.host.id), _to_body(s), session, CAROL)
    listed = rec_api.list_recoveries(str(s.host.id), None, session)["recoveries"]
    assert [r["id"] for r in listed] == [out["recovery_id"]]
    assert listed[0]["target"] == "web02.lab" and listed[0]["kind"] == "restore_to"
    view = rec_api.cancel_recovery(out["recovery_id"], session, CAROL)
    assert view["state"] == "canceled"
    rec = session.get(models.BackupRecovery, uuid.UUID(out["recovery_id"]))
    assert "token" not in recovery.options(rec)
    _result(session, s.nas.id, out["id"], s.policy, "transfer_grant")
    assert _runs(sent, "transfer") == []  # a canceled recovery goes no further
    assert BOB.userid != CAROL.userid
