# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A copy-then-switch move keeps the repository's key; switching it to the
tenant's own key is a separate confirmed step through the existing rekey,
read back on the tenant's key host (ROADMAP 28.5, decided 2026-12-27)."""

# pylint: disable=redefined-outer-name,unused-argument,unused-import,protected-access

import json
import uuid
from datetime import datetime
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.api import backups_key_host as kh_api
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_key_host as key_host
from backend.services import backup_key_host_runs as runs
from backend.services import backup_rekey as rekey
from backend.services import backup_tenant_key as tenant_key
from backend.services import backup_tenant_rewrap as rewrap
from backend.services import backup_tenant_switch as switch
from tests.services.test_backup_results import _host, _result, _setup
from tests.test_backup_tenant_key import saas  # noqa: F401
from tests.test_backups_api import MANAGER, sent  # noqa: F401

PQ_PUBLIC = (
    "restate-public-key 1\nkem ML-KEM-1024+X448\nid 0011223344556677\nkey AAAA\n"
)
OLD_PUBLIC = (
    "-----BEGIN PGP PUBLIC KEY BLOCK-----\nold\n-----END PGP PUBLIC KEY BLOCK-----\n"
)
PQ_ID = "0011223344556677"


def _moved(session, s, status="switched", key_kind="post-quantum"):
    s.policy.encrypt_public_key = OLD_PUBLIC
    s.policy.encrypt_fingerprint = "O" * 40
    s.policy.encrypt_key_ref = "sysmanage/backup-keys/old"
    s.policy.host_abilities = json.dumps(["rekey"])
    s.policy.storage_abilities = json.dumps(["rekey_undo", key_host.STORAGE_ABILITY])
    session.add(models.BackupPolicyKey(
        policy_id=s.policy.id, fingerprint="O" * 40, key_ref="sysmanage/backup-keys/old",
        created_at=datetime(2026, 11, 1),
    ))  # fmt: skip
    session.add(models.BackupTenantKey(
        public_key=PQ_PUBLIC if key_kind == "post-quantum" else OLD_PUBLIC,
        fingerprint=PQ_ID, key_kind=key_kind, saved_at=datetime(2026, 12, 1),
    ))  # fmt: skip
    session.add(models.BackupMove(
        policy_id=s.policy.id, target_id=s.target.id, from_target_id=s.target.id,
        repo_dir="web", status=status, created_at=datetime(2026, 12, 1),
        updated_at=datetime(2026, 12, 1),
    ))  # fmt: skip
    session.commit()


def _keyhost(session):
    host = _host(session, fqdn="keys.lab", status="up")
    session.add(models.BackupKeyHost(
        host_id=host.id, set_at=datetime(2026, 12, 27), key_state="installed",
        key_id=PQ_ID, abilities=json.dumps(list(key_host.OPS)),
    ))  # fmt: skip
    session.commit()
    return host


class _InPlace:
    """backup_engine's tenant_key_in_place, as far as the server sees it."""

    def __init__(self):
        self.calls = []

    def tenant_key_encryption(self, *args, **kwargs):  # the fresh-repository path
        raise AssertionError("a moved host must not start a fresh repository")

    def tenant_key_in_place(self, db, policy, host, key):
        self.calls.append(key["fingerprint"])
        policy.encrypt_public_key = key["public_key"]
        policy.encrypt_fingerprint = key["fingerprint"]
        policy.encrypt_key_ref = None
        policy.tenant_keyed = True


@pytest.fixture
def inplace(saas):
    found = _InPlace()
    with patch.object(tenant_key, "engine", return_value=found), patch.object(
        rekey, "_engine", return_value=found
    ):
        yield found


def test_a_move_under_way_is_never_switched(session, sent, inplace):
    s = _setup(session)
    _moved(session, s, status="copying")
    assert switch.holds(session, s.policy)
    assert tenant_key.encrypt_first(session, s.policy, s.host) is None
    assert switch.unavailable(session, s.policy) == "moving"


def test_a_moved_host_waits_for_the_confirmed_switch(session, sent, inplace):
    s = _setup(session)
    _moved(session, s)
    assert tenant_key.encrypt_first(session, s.policy, s.host) is None
    assert not inplace.calls  # no fresh repository either
    offers = switch.offers(session)
    assert offers == [{"host_id": str(s.host.id), "fqdn": s.host.fqdn,
                       "reason": "key_host", "rewrap": False,
                       "rewrap_version": rewrap.RESTATE_REWRAP_VERSION}]  # fmt: skip


def test_an_openpgp_tenant_key_cannot_switch_in_place(session, sent, inplace):
    s = _setup(session)
    _moved(session, s, key_kind="openpgp")
    _keyhost(session)
    assert switch.unavailable(session, s.policy) == "key_not_post_quantum"
    assert not switch.holds(session, s.policy)  # the fresh-repository path


def test_the_switch_needs_confirmation_and_a_key_host(session, sent, inplace):
    s = _setup(session)
    _moved(session, s)
    body = kh_api.SwitchBody(confirm=False)
    with pytest.raises(HTTPException) as refused:
        kh_api.tenant_switch_in_place(str(s.host.id), body, session, MANAGER)
    assert refused.value.status_code == 409
    with pytest.raises(HTTPException) as refused:
        kh_api.tenant_switch_in_place(str(s.host.id), kh_api.SwitchBody(confirm=True),
                                      session, MANAGER)  # fmt: skip
    assert "key host" in refused.value.detail


def test_switch_rekey_read_back_on_the_key_host_then_old_keys_retire(
    session, sent, inplace
):
    s = _setup(session)
    _moved(session, s)
    keys = _keyhost(session)
    kh_api.tenant_switch_in_place(str(s.host.id), kh_api.SwitchBody(confirm=True),
                                  session, MANAGER)  # fmt: skip
    assert inplace.calls == [PQ_ID]
    assert s.policy.tenant_keyed and s.policy.tenant_switch_at is not None
    # The existing rekey now moves the older files to the tenant's key.
    state = rekey.state(session, s.policy)
    assert state["state"] == rekey.IDLE and state["key_id"] == PQ_ID
    assert state["tenant_switch"] is True
    rekey.start(session, s.policy, jobs.now())
    assert rekey.grant_rekey_to(s.policy) == [PQ_ID]
    # A good rekey's read-back runs on the key host, with the tenant key alone.
    rekey._queue_check(session, s.policy)
    held = session.query(models.BackupRun).filter(
        models.BackupRun.action == rekey.CHECK).one()  # fmt: skip
    assert held.host_id == keys.id
    grant = session.query(models.BackupRun).filter(
        models.BackupRun.action == runs.GRANT).one()  # fmt: skip
    from backend.services import backup_results as results  # noqa: PLC0415

    results.record_result(session, grant.host_id, _result(grant))
    assert sent[-1][2]["op"] == "verify" and "needs_key" not in sent[-1][2]
    results.record_result(session, held.host_id, _result(held))
    assert s.policy.rekey_checked_at is not None
    # Dropping the undo journal retires the keys SysManage held.
    run = rekey.drop_undo(session, s.policy, "admin@example.com")
    results.record_result(session, run.host_id, _result(run, removed=True))
    row = session.query(models.BackupPolicyKey).filter(
        models.BackupPolicyKey.key_ref.isnot(None)).one()  # fmt: skip
    assert row.retired_at is not None


def test_a_read_back_with_no_key_host_fails_with_the_reason(session, sent, inplace):
    s = _setup(session)
    _moved(session, s)
    s.policy.tenant_switch_at = jobs.now()
    s.policy.tenant_keyed = True
    session.commit()
    switch.queue_check(session, s.policy, rekey.CHECK)
    run = session.query(models.BackupRun).filter(
        models.BackupRun.action == rekey.CHECK).one()  # fmt: skip
    assert run.status == "failed" and "key host" in run.message
