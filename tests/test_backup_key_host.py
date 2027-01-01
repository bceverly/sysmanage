# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The tenant's key host (ROADMAP 28.5, decided 2026-12-27): restores,
browsing, verification and drills of a repository on the tenant's own key
decrypt on one of the tenant's hosts, which holds the secret key the server
never sees; the server only coordinates a storage-host grant and the read."""

# pylint: disable=redefined-outer-name,unused-argument,unused-import,protected-access

import json
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.api import backups as api
from backend.api import backups_browse as browse_api
from backend.api import backups_key_host as kh_api
from backend.persistence import models
from backend.services import backup_drill, backup_jobs as jobs
from backend.services import backup_key_host as key_host
from backend.services import backup_key_host_ops as ops
from backend.services import backup_key_host_runs as runs
from backend.services import backup_results as results
from backend.services import backup_tenant_key as tenant_key
from backend.services import backup_verify
from tests.services.test_backup_results import _host, _result, _setup
from tests.test_backup_tenant_key import PUBLIC, saas  # noqa: F401
from tests.test_backups_api import MANAGER, RESTORER, sent  # noqa: F401

SNAP = "2026-12-20T010000Z"
FPR = "T" * 40


def _tenant_keyed(session, s):
    s.policy.encrypt_public_key = PUBLIC
    s.policy.encrypt_fingerprint = FPR
    s.policy.encrypt_key_ref = None
    s.policy.tenant_keyed = True
    s.policy.storage_abilities = json.dumps([key_host.STORAGE_ABILITY])
    session.add(models.BackupTenantKey(
        public_key=PUBLIC, fingerprint=FPR, key_kind="openpgp",
        saved_at=datetime(2026, 12, 1),
    ))  # fmt: skip
    session.add(models.BackupSnapshot(
        id=uuid.uuid4(), policy_id=s.policy.id, host_id=s.host.id, name=SNAP,
        signed=True, seen_at=datetime(2026, 12, 20),
    ))  # fmt: skip
    session.commit()


def _keyhost(session, fqdn="keys.lab", ready=True):
    host = _host(session, fqdn=fqdn, status="up")
    row = models.BackupKeyHost(host_id=host.id, set_at=datetime(2026, 12, 27))
    if ready:
        row.key_state = key_host.INSTALLED
        row.key_id = FPR
        row.abilities = json.dumps(list(key_host.OPS))
        row.checked_at = datetime(2026, 12, 27)
    session.add(row)
    session.commit()
    return host


def _runs(session, action):
    return (
        session.query(models.BackupRun)
        .filter(models.BackupRun.action == action)
        .order_by(models.BackupRun.queued_at)
        .all()
    )


def _answer(session, run, status="ok", **result):
    results.record_result(session, run.host_id, _result(run, status, **result))
    session.commit()


def _body(**extra):
    return api.RestoreBody(snapshot=SNAP, include=["/etc/nginx"], **extra)


def test_without_a_key_host_a_restore_says_how_to_get_one(session, sent, saas):
    s = _setup(session)
    _tenant_keyed(session, s)
    with pytest.raises(HTTPException) as refused:
        api.backup_restore(str(s.host.id), _body(), session, RESTORER)
    assert refused.value.status_code == 409
    assert "key host" in refused.value.detail
    assert not sent


def test_a_restore_is_granted_then_decrypted_on_the_key_host(session, sent, saas):
    s = _setup(session)
    _tenant_keyed(session, s)
    keys = _keyhost(session)
    out = api.backup_restore(str(s.host.id), _body(), session, RESTORER)
    assert out["key_host"]["fqdn"] == "keys.lab"
    held = session.get(models.BackupRun, uuid.UUID(out["id"]))
    assert held.host_id == keys.id and held.action == jobs.RESTORE
    assert held.command_id is None  # held until the grant is written
    # 1. Only the storage host was asked: a grant, with the token's hash.
    assert [call[0] for call in sent] == [str(s.nas.id)]
    grant_params = sent[-1][2]
    assert grant_params["action"] == runs.AGENT_GRANT
    assert grant_params["snapshot"] == SNAP and len(grant_params["token_sha256"]) == 64
    assert "token" not in grant_params
    grant = _runs(session, runs.GRANT)[-1]
    assert json.loads(grant.parameters)["token"].startswith("rsp_")
    # 2. The grant is written: the read goes to the key host with the token.
    _answer(session, grant, client=runs.client(grant.id))
    host_id, _cmd, params = sent[-1]
    assert host_id == str(keys.id)
    assert params["action"] == runs.AGENT_ACTION and params["op"] == "restore"
    assert params["token"].startswith("rsp_")
    assert params["proxy"]["url"].endswith(f"/v1/kh-{grant.id}")
    assert params["in_place"] is False and "needs_key" not in params
    # The token is in no stored row.
    assert "token" not in json.loads(grant.parameters)
    assert "token" not in json.loads(session.get(models.BackupRun, held.id).parameters)
    audit = (
        session.query(models.AuditLog)
        .order_by(models.AuditLog.timestamp.desc())
        .first()
    )
    assert "key host" in audit.description


def test_a_failed_grant_fails_the_held_read(session, sent, saas):
    s = _setup(session)
    _tenant_keyed(session, s)
    _keyhost(session)
    out = api.backup_restore(str(s.host.id), _body(), session, RESTORER)
    grant = _runs(session, runs.GRANT)[-1]
    _answer(session, grant, status="failed")
    held = session.get(models.BackupRun, uuid.UUID(out["id"]))
    assert held.status == "failed" and "grant" in held.message
    assert len(sent) == 1  # nothing went to the key host


def test_into_place_only_for_the_key_hosts_own_backups(session, sent, saas):
    s = _setup(session)
    _tenant_keyed(session, s)
    _keyhost(session)
    with pytest.raises(HTTPException) as refused:
        api.backup_restore(str(s.host.id), _body(in_place=True, dry_run=True),
                           session, RESTORER)  # fmt: skip
    assert refused.value.status_code == 409 and "staging" in refused.value.detail
    # The key host restoring its own snapshot may restore into place.
    session.query(models.BackupKeyHost).delete()
    s.host.status = "up"
    session.add(models.BackupKeyHost(
        host_id=s.host.id, set_at=datetime(2026, 12, 27), key_state="installed",
        key_id=FPR, abilities=json.dumps(list(key_host.OPS)),
    ))  # fmt: skip
    session.commit()
    api.backup_restore(str(s.host.id), _body(in_place=True, dry_run=True),
                       session, RESTORER)  # fmt: skip
    _answer(session, _runs(session, runs.GRANT)[-1])
    assert sent[-1][2]["in_place"] is True


@pytest.mark.parametrize(
    "change, code",
    [
        (lambda row, host: setattr(host, "status", "down"), "offline"),
        (lambda row, host: setattr(row, "key_id", "U" * 40), "mismatch"),
        (lambda row, host: setattr(row, "key_state", "unsafe"), "unsafe"),
        (lambda row, host: setattr(row, "key_state", None), "not_checked"),
        (lambda row, host: setattr(row, "abilities", "[]"), "restate"),
    ],
)
def test_each_reason_refuses_with_its_own_text(session, sent, saas, change, code):
    s = _setup(session)
    _tenant_keyed(session, s)
    keys = _keyhost(session)
    change(key_host.current(session), keys)
    session.commit()
    with pytest.raises(key_host.KeyHostRefused) as refused:
        key_host.key_host_for(session, s.policy, "restore")
    assert refused.value.code == code
    assert refused.value.detail == key_host.refusal_text(code, "keys.lab")


def test_a_storage_host_that_cannot_grant_is_named(session, sent, saas):
    s = _setup(session)
    _tenant_keyed(session, s)
    _keyhost(session)
    s.policy.storage_abilities = "[]"
    with pytest.raises(key_host.KeyHostRefused) as refused:
        key_host.key_host_for(session, s.policy, "list")
    assert refused.value.code == "storage_restate"


def test_browsing_lists_on_the_key_host(session, sent, saas):
    s = _setup(session)
    _tenant_keyed(session, s)
    s.policy.host_abilities = json.dumps(["list"])
    keys = _keyhost(session)
    body = browse_api.BrowseBody(snapshot=SNAP, path="/etc")
    out = browse_api.browse_snapshot(str(s.host.id), body, session, RESTORER)
    assert out["action"] == jobs.LIST and out["host_id"] == str(keys.id)
    _answer(session, _runs(session, runs.GRANT)[-1])
    assert sent[-1][2]["op"] == "list" and sent[-1][2]["path"] == "/etc"


def test_scheduled_verification_reads_on_the_key_host(session, sent, saas):
    s = _setup(session)
    _tenant_keyed(session, s)
    keys = _keyhost(session)
    s.policy.host_abilities = json.dumps(["verify", "decrypt"])
    with patch.object(backup_verify, "due", return_value=True), patch.object(
        backup_verify, "storage_full", return_value=False
    ):
        assert backup_verify.maybe_verify(session, s.policy, s.host, jobs.now())
    held = _runs(session, jobs.VERIFY)[-1]
    assert held.host_id == keys.id
    grant = sent[-1][2]
    assert "snapshot" not in grant  # the whole repository


def test_without_a_key_host_verification_waits(session, sent, saas):
    s = _setup(session)
    _tenant_keyed(session, s)
    s.policy.host_abilities = json.dumps(["verify", "decrypt"])
    with patch.object(backup_verify, "due", return_value=True):
        assert (
            backup_verify.maybe_verify(session, s.policy, s.host, jobs.now()) is False
        )


def test_a_drill_on_the_key_host_is_restore_evidence(session, sent, saas):
    s = _setup(session)
    _tenant_keyed(session, s)
    _keyhost(session)
    out = kh_api.key_host_drill(str(s.host.id), session, MANAGER)
    assert out["action"] == runs.DRILL
    with pytest.raises(HTTPException) as busy:
        kh_api.key_host_drill(str(s.host.id), session, MANAGER)
    assert busy.value.status_code == 409
    _answer(session, _runs(session, runs.GRANT)[-1])
    assert sent[-1][2]["op"] == "drill" and sent[-1][2]["snapshot"] == SNAP
    drill = _runs(session, runs.DRILL)[-1]
    _answer(session, drill)
    found = backup_drill.evidence(session, s.policy)
    assert found and found[0]["kind"] == "drill"


def test_a_scheduled_drill_of_a_tenant_keyed_host_builds_no_vm(session, sent, saas):
    s = _setup(session)
    _tenant_keyed(session, s)
    _keyhost(session)
    row = models.BackupDrillPolicy(
        host_id=s.host.id, hypervisor_host_id=s.nas.id, enabled=True, interval_days=7,
        created_by="admin@example.com", updated_at=datetime(2026, 12, 1),
    )  # fmt: skip
    session.add(row)
    session.commit()
    assert backup_drill.start(session, object(), row, jobs.now()) is None
    assert _runs(session, runs.DRILL) and not _runs(session, "clone")


def test_a_grant_that_never_answers_expires_and_takes_the_token(session, sent, saas):
    s = _setup(session)
    _tenant_keyed(session, s)
    _keyhost(session)
    out = api.backup_restore(str(s.host.id), _body(), session, RESTORER)
    grant = _runs(session, runs.GRANT)[-1]
    grant.queued_at = jobs.now() - timedelta(hours=3)
    session.commit()
    assert runs.expire(session) == 1
    assert "token" not in json.loads(grant.parameters)
    assert session.get(models.BackupRun, uuid.UUID(out["id"])).status == "failed"


def test_setting_the_key_host_asks_it_what_it_holds(session, sent, saas):
    s = _setup(session)
    _tenant_keyed(session, s)
    keys = _host(session, fqdn="keys.lab", status="up")
    status = kh_api.set_key_host(kh_api.KeyHostBody(host_id=str(keys.id)), session,
                                 MANAGER)  # fmt: skip
    assert status["key_host"]["host"]["fqdn"] == "keys.lab"
    assert status["key_host"]["reason"] == "not_checked"
    host_id, _cmd, params = sent[-1]
    assert host_id == str(keys.id) and params["action"] == key_host.AGENT_CHECK
    check = _runs(session, key_host.CHECK)[-1]
    _answer(session, check, state="installed", key_ids=[FPR], kinds=["openpgp"],
            abilities=list(key_host.OPS), problems=[])  # fmt: skip
    view = key_host.view(session)
    assert view["ready"] is True and view["matches"] is True
    # Taking it away: reads refuse again.
    kh_api.clear_key_host(session, MANAGER)
    assert key_host.reason(session) == "no_key_host"


def test_a_report_for_another_host_changes_nothing(session, sent, saas):
    s = _setup(session)
    _tenant_keyed(session, s)
    _keyhost(session, ready=False)
    run = models.BackupRun(policy_id=s.policy.id, host_id=s.host.id,
                           action=key_host.CHECK, status="ok", queued_at=jobs.now())  # fmt: skip
    key_host.after_check(session, run, s.policy, {"state": "installed"})
    assert key_host.current(session).key_state is None


def test_a_repository_moved_in_place_still_takes_the_old_keys(session, sent, saas):
    s = _setup(session)
    _tenant_keyed(session, s)
    _keyhost(session)
    s.policy.tenant_switch_at = jobs.now()
    session.commit()
    api.backup_restore(str(s.host.id), _body(), session, RESTORER)
    _answer(session, _runs(session, runs.GRANT)[-1])
    assert sent[-1][2]["needs_key"] is True
    # Its read-back is with the tenant's key alone.
    ops.verify(session, s.policy, "rekey_check", alone=True)
    _answer(session, _runs(session, runs.GRANT)[-1])
    assert "needs_key" not in sent[-1][2]
