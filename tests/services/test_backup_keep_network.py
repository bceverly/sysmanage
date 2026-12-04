# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Whose network settings a whole-host restore keeps (ROADMAP 27.2), and a
clone's child host step once the copy is up.

The operator chooses on every whole-host restore; the default keeps the
network of a machine other than the one the snapshot came from.  The choice
goes to the agent (a restore onto another host) or into the installer seed
(a clone, a migration), and is kept on the recovery and in the audit log."""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import uuid

from backend.api import backups_clone as clone_api
from backend.api import backups_recovery as rec_api
from backend.persistence import models
from backend.services import backup_recovery as recovery
from backend.services import backup_seed_network as seed_network
from tests.services.test_backup_clone import (  # noqa: F401  pylint: disable=unused-import
    SEED,
    VM,
    _body,
    _lab,
    eng,
    plans,
)
from tests.services.test_backup_recovery import (
    CAROL,
    _replacement,
    _result,
    _runs,
    _to_body,
)
from tests.services.test_backup_results import _host
from tests.test_backups_api import sent  # noqa: F401  pylint: disable=unused-import


def _audit(session, description):
    return (
        session.query(models.AuditLog)
        .filter(models.AuditLog.description == description)
        .one()
    )


def _restore_to(session, sent, **over):
    s = _lab(session)
    onto = _replacement(session, s)
    out = rec_api.restore_to(str(s.host.id), _to_body(s, **over), session, CAROL)
    _result(session, s.nas.id, out["id"], s.policy, "transfer_grant")
    ((onto_id, _kind, params),) = _runs(sent, "transfer")
    assert onto_id == str(onto.id)
    rec = session.get(models.BackupRecovery, uuid.UUID(out["recovery_id"]))
    return rec, params


def test_a_restore_onto_another_host_keeps_its_network_by_default(session, sent, eng):
    rec, params = _restore_to(session, sent)
    assert params["keep_network"] is True
    assert recovery.options(rec)["keep_network"] is True
    assert recovery.view(session, rec)["keep_network"] is True
    audit = _audit(session, "Restore onto another host started")
    assert audit.details["keep_network"] is True


def test_the_operator_can_restore_the_snapshots_network_instead(session, sent, eng):
    rec, params = _restore_to(session, sent, keep_network=False)
    assert params["keep_network"] is False
    assert recovery.options(rec)["keep_network"] is False
    assert _audit(session, "Restore onto another host started").details[
        "keep_network"] is False  # fmt: skip


def _clone(session, body, seed=SEED):
    s = body["s"]
    out = clone_api.clone_host(str(s.host.id), body["body"], session, CAROL)
    _result(session, s.nas.id, out["id"], s.policy, "clone",
            result={"status": "ok", "clone": {"seed": seed, "vm": VM}})  # fmt: skip
    return recovery.by_run(session, uuid.UUID(out["id"]))


def test_a_clone_keeps_the_network_its_installer_gave_it(session, sent, eng, plans):
    s = _lab(session)
    rec = _clone(session, {"s": s, "body": _body(s)})
    (req,) = eng[1].requests
    assert req.seed == seed_network.apply(SEED, True)
    assert "--exclude /etc/NetworkManager/system-connections" in req.seed
    assert recovery.options(rec)["keep_network"] is True
    assert _audit(session, "Clone to a virtual machine started").details["keep_network"]


def test_a_clone_can_take_the_snapshots_network(session, sent, eng, plans):
    s = _lab(session)
    rec = _clone(session, {"s": s, "body": _body(s, keep_network=False)})
    (req,) = eng[1].requests
    assert "--exclude /etc/netplan" not in req.seed and "--as" in req.seed
    assert recovery.options(rec)["keep_network"] is False


def test_a_seed_without_its_restore_is_never_installed(session, sent, eng, plans):
    s = _lab(session)
    rec = _clone(session, {"s": s, "body": _body(s)},
                 seed="#cloud-config\nautoinstall:\n  version: 1\n")  # fmt: skip
    assert rec.state == "failed" and "network choice" in rec.message
    assert eng[1].requests == [] and plans == []


def test_the_child_hosts_step_moves_on_once_the_copy_is_up(session, sent, eng, plans):
    s = _lab(session)
    rec = _clone(session, {"s": s, "body": _body(s)})
    child = session.get(models.HostChild, rec.child_id)
    assert child.installation_step.startswith("Installing from the snapshot")
    # The plan finished: the VM runs, its agent has not enrolled yet.
    child.status = "running"
    session.commit()
    recovery.tick(session)
    session.refresh(child)
    assert child.installation_step == (
        "Installed and started; waiting for the new host to enroll"
    )
    # The copy enrolled while its row still said creating: both move on.
    child.status = "creating"
    copy = _host(session, fqdn="web01-copy.lab")
    child.child_host_id = copy.id
    session.commit()
    recovery.tick(session)
    session.refresh(child)
    session.refresh(rec)
    assert child.status == "running"
    assert child.installation_step == "Enrolled as a new host: web01-copy.lab"
    assert child.installation_step_at is not None
    assert rec.state == "done"
