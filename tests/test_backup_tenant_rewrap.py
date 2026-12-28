# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A post-quantum repository moved onto the tenant's own post-quantum key in
place with restate RESTATE_REWRAP_VERSION's ``rekey --rewrap`` (ROADMAP 28.5): the gate on
every machine's feature report, the stale-journal guard, the rewrap runs,
restate's refusals said in words, the storage host's proof that only the
tenant's key is left, and the off-site copy on an older proxy."""

# pylint: disable=redefined-outer-name,unused-argument,unused-import,protected-access

import json
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.api import backups_key_host as kh_api
from backend.api import backups_rekey as rekey_api
from backend.persistence import models
from backend.services import backup_host_reply
from backend.services import backup_jobs as jobs
from backend.services import backup_key_release as release
from backend.services import backup_keys_read
from backend.services import backup_rekey as rekey
from backend.services import backup_rekey_replica as replica_rewrap
from backend.services import backup_results as results
from backend.services import backup_tenant_key as tenant_key
from backend.services import backup_tenant_rewrap as rewrap
from backend.services import backup_tenant_switch as switch
from tests.services.test_backup_results import _result, _setup
from tests.test_backup_tenant_key import saas  # noqa: F401
from tests.test_backup_tenant_switch import (  # noqa: F401
    PQ_ID,
    _InPlace,
    _keyhost,
    _moved,
)
from tests.test_backups_api import MANAGER, sent  # noqa: F401

OLD_PQ_ID = "8899AABBCCDDEEFF"
OLD_PQ = f"restate-public-key 1\nkem ML-KEM-1024+X448\nid {OLD_PQ_ID}\nkey BBBB\n"
OLD_PQ_SECRET = (
    f"restate-secret-key 1\nkem ML-KEM-1024+X448\nid {OLD_PQ_ID}\nkey CCCC\n"
)
HOST_ALL = ["rekey", rewrap.ABILITY]


class _Rewrap(_InPlace):
    """backup_engine 2026-12-28: switches a post-quantum repository too."""

    TENANT_KEY_REWRAP = True

    def __init__(self):
        super().__init__()
        self.rewraps = []

    def tenant_key_in_place(self, db, policy, host, key, rewrap=False):
        self.rewraps.append(rewrap)
        super().tenant_key_in_place(db, policy, host, key)


@pytest.fixture
def rw_engine(saas):
    found = _Rewrap()
    with patch.object(tenant_key, "engine", return_value=found), patch.object(
        rekey, "_engine", return_value=found
    ):
        yield found


def _pq_repo(session, s, host=True, storage=True):
    """A moved repository sealed to SysManage's post-quantum key."""
    _moved(session, s)
    s.policy.encrypt_public_key = OLD_PQ
    s.policy.encrypt_fingerprint = OLD_PQ_ID
    s.policy.host_abilities = json.dumps(HOST_ALL if host else ["rekey"])
    storage_list = ["rekey_undo", "key_host_grant"] + (
        [rewrap.ABILITY] if storage else []
    )
    s.policy.storage_abilities = json.dumps(storage_list)
    session.commit()


# --- reported abilities are kept --------------------------------------------


def test_the_rewrap_abilities_are_kept_not_dropped():
    policy = models.BackupPolicy(config_version=1)
    jobs.store_storage_abilities(policy, ["rekey_rewrap", "copy_rewrap", "rekey_sums",
                                          "unknown"])  # fmt: skip
    assert set(jobs.storage_abilities(policy)) == {
        "rekey_rewrap", "copy_rewrap", "rekey_sums"}  # fmt: skip
    backup_host_reply.store_abilities(policy, ["rekey", "rekey_rewrap", "x"])
    assert set(jobs.abilities(policy)) == {"rekey", "rekey_rewrap"}


# --- the gate ---------------------------------------------------------------


@pytest.mark.parametrize(
    "host, storage", [(False, True), (True, False), (False, False)]
)
def test_a_pq_repository_waits_for_restate_with_rekey_rewrap(
    session, sent, rw_engine, host, storage
):
    s = _setup(session)
    _pq_repo(session, s, host=host, storage=storage)
    _keyhost(session)
    assert switch.unavailable(session, s.policy) == rewrap.RESTATE_TOO_OLD
    # Elsewhere it starts afresh on the tenant's key, as before RESTATE_REWRAP_VERSION.
    assert not switch.holds(session, s.policy)
    with pytest.raises(HTTPException) as refused:
        kh_api.tenant_switch_in_place(str(s.host.id), kh_api.SwitchBody(confirm=True),
                                      session, MANAGER)  # fmt: skip
    assert rewrap.RESTATE_REWRAP_VERSION in refused.value.detail


def test_the_old_refusal_is_gone_once_every_machine_takes_it(session, sent, rw_engine):
    s = _setup(session)
    _pq_repo(session, s)
    _keyhost(session)
    assert switch.unavailable(session, s.policy) is None
    assert switch.holds(session, s.policy)  # waits for the confirmed switch
    assert switch.offers(session)[0]["rewrap"] is True
    assert switch.offers(session)[0]["reason"] is None


def test_an_older_engine_is_named_as_the_reason(session, sent, rw_engine):
    s = _setup(session)
    _pq_repo(session, s)
    _keyhost(session)
    rw_engine.TENANT_KEY_REWRAP = False
    assert switch.unavailable(session, s.policy) == rewrap.ENGINE_TOO_OLD
    assert "engine" in kh_api._switch_text(rewrap.ENGINE_TOO_OLD)


def test_a_stale_undo_journal_blocks_the_switch(session, sent, rw_engine):
    s = _setup(session)
    _pq_repo(session, s)
    _keyhost(session)
    # An earlier rekey (OpenPGP onto SysManage's PQ key) never dropped its
    # journal: an undo would restore ITS entries, the oldest.
    s.policy.rekey_requested_at = datetime(2026, 12, 1)
    s.policy.rekey_checked_at = datetime(2026, 12, 2)
    session.commit()
    assert switch.unavailable(session, s.policy) == rewrap.JOURNAL_PENDING
    assert "undo journal" in kh_api._switch_text(rewrap.JOURNAL_PENDING)
    s.policy.rekey_undo_dropped_at = datetime(2026, 12, 3)
    session.commit()
    assert switch.unavailable(session, s.policy) is None


# --- end to end -------------------------------------------------------------


def _switched(session, s, rw_engine):
    _pq_repo(session, s)
    keyhost = _keyhost(session)
    kh_api.tenant_switch_in_place(str(s.host.id), kh_api.SwitchBody(confirm=True),
                                  session, MANAGER)  # fmt: skip
    assert rw_engine.rewraps == [True]
    return keyhost


def _run(session, action):
    return (
        session.query(models.BackupRun)
        .filter(models.BackupRun.action == action)
        .order_by(models.BackupRun.queued_at.desc())
        .first()
    )


def _start_and_tick(session, s):
    rekey.start(session, s.policy, jobs.now())
    s.policy.storage_acked_version = s.policy.config_version
    session.commit()
    assert rekey.grant_rekey_to(s.policy) == [PQ_ID]  # the tenant's id only
    assert rekey.tick(session, s.policy)
    return _run(session, rekey.REKEY)


REWRAPPED = {"files": 12, "bytes": 49152, "already_post_quantum": 3, "failed": 0,
             "failures": [], "staged": 0, "signed_snapshots": 0, "resigned": 0,
             "sums_rewritten": 0, "stopped": False, "rewrap": True,
             "rewrapped": 9}  # fmt: skip


def _rw(**over):
    """restate's rekey result with some counts changed."""
    return {**REWRAPPED, **over}


def test_the_preview_and_the_run_ask_for_a_rewrap(session, sent, rw_engine):
    s = _setup(session)
    _switched(session, s, rw_engine)
    state = rekey.state(session, s.policy)
    assert state["rewrap"] is True and state["key_id"] == PQ_ID
    preview = rekey.preview(session, s.policy, "admin@example.com")
    params = json.loads(preview.parameters)
    assert params["rewrap"] is True and params["dry_run"] is True
    assert "needs_key" not in params  # a dry run needs no key
    results.record_result(session, preview.host_id, _result(
        preview, **_rw(files=9, rewrapped=9)))  # fmt: skip
    shown = rekey.state(session, s.policy)["preview"]["result"]
    assert shown["rewrapped"] == 9 and shown["rewrap"] is True
    run = _start_and_tick(session, s)
    params = json.loads(run.parameters)
    assert params["rewrap"] is True and params["needs_key"] is True


def test_the_old_pq_secret_is_released_for_the_run_alone(session, sent, rw_engine):
    s = _setup(session)
    _switched(session, s, rw_engine)
    run = _start_and_tick(session, s)
    run.status = "running"
    session.commit()
    with patch.object(backup_keys_read, "secret_keys", return_value=[OLD_PQ_SECRET]), \
            patch.object(release, "_rekey_signers", return_value=[]):  # fmt: skip
        answer = release.release_answer(session, str(run.host_id), str(run.id))
    assert answer["keys"] == [OLD_PQ_SECRET]  # from OpenBAO, for this run
    assert OLD_PQ_SECRET not in (run.parameters or "")
    assert run.key_released_at is not None


def test_an_older_proxy_is_refused_up_front_in_words(session, sent, rw_engine):
    s = _setup(session)
    _switched(session, s, rw_engine)
    run = _start_and_tick(session, s)
    payload = _result(run, status="failed", error=(
        "rekey: a restate-proxy of 6.0.0.12 or before does not take a rewrapped "
        "header"))  # fmt: skip
    results.record_result(session, run.host_id, payload)
    assert run.status == "failed" and rewrap.RESTATE_REWRAP_VERSION in run.message
    assert "6.0.0.12 or before" in run.message  # restate's own words kept
    assert rekey.state(session, s.policy)["state"] == rekey.FAILED


def test_the_wrong_key_fails_each_file_exit_3_and_is_explained(
    session, sent, rw_engine
):
    s = _setup(session)
    _switched(session, s, rw_engine)
    run = _start_and_tick(session, s)
    results.record_result(session, run.host_id, _result(
        run, status="incomplete", **_rw(files=0, rewrapped=0, failed=12,
        failures=[{"file": "packs/ab/abcd", "error": "sealed to 0123456789ABCDEF, and "
                   "no secret key for it was given"}])))  # fmt: skip
    assert run.exit_code == 3 and run.status == "incomplete"
    assert "not handed over" in (run.message or "")
    assert rekey.state(session, s.policy)["state"] == rekey.FAILED
    assert not _run(session, rekey.CHECK)


def test_a_missing_decrypt_with_exit_2_is_explained(session, sent, rw_engine):
    s = _setup(session)
    _switched(session, s, rw_engine)
    run = _start_and_tick(session, s)
    payload = _result(run, status="failed", error=(
        "rekey --rewrap: give the post-quantum secret key the files are sealed to "
        "now with --decrypt-with"))  # fmt: skip
    results.record_result(session, run.host_id, payload)
    assert run.exit_code == 2 and "secret key" in run.message


def _confirmed(session, s, keys, wrapping="post-quantum", unreadable=0):
    """The key host read back; the storage host's du answers."""
    check = _run(session, rekey.CHECK)
    grant = _run(session, "kh_grant")
    results.record_result(session, grant.host_id, _result(grant))
    results.record_result(session, check.host_id, _result(check))
    assert s.policy.rekey_checked_at is None  # not yet: the storage host proves it
    du = _run(session, rewrap.CONFIRM_DU)
    assert str(du.host_id) == str(s.target.storage_host_id)
    assert json.loads(du.parameters)["action"] == "du"
    results.record_result(session, du.host_id, _result(du, du={
        "wrapping": wrapping, "unreadable_files": unreadable,
        "post_quantum_files": 15, "openpgp_files": 0, "keys": keys}))  # fmt: skip
    return du


def test_rewrap_end_to_end_then_drop_undo_retires_the_old_keys(
    session, sent, rw_engine
):
    s = _setup(session)
    _switched(session, s, rw_engine)
    run = _start_and_tick(session, s)
    results.record_result(session, run.host_id, _result(run, **REWRAPPED))
    assert rekey.state(session, s.policy)["rekey"]["result"]["rewrapped"] == 9
    du = _confirmed(session, s, [PQ_ID.lower()])
    assert du.status == "ok"
    assert rekey.state(session, s.policy)["state"] == rekey.CHECKING
    meta = _run(session, rewrap.CONFIRM_CHECK)
    assert json.loads(meta.parameters)["action"] == "check"
    results.record_result(session, meta.host_id, _result(meta, metadata_only=True))
    assert s.policy.rekey_checked_at is not None
    state = rekey.state(session, s.policy)
    assert state["state"] == rekey.UNDO_PENDING  # the undo stays until the drop
    assert state["confirm"]["keys"] == [PQ_ID]
    assert rekey.grant_rekey_to(s.policy) == []  # the rekey leaves the grant
    drop = rekey.drop_undo(session, s.policy, "admin@example.com")
    results.record_result(session, drop.host_id, _result(drop, removed=True))
    assert s.policy.rekey_undo_dropped_at is not None
    assert not rewrap.stale_journal(s.policy)
    row = session.query(models.BackupPolicyKey).filter(
        models.BackupPolicyKey.key_ref.isnot(None)).one()  # fmt: skip
    assert row.retired_at is not None  # SysManage's old key opens nothing now


def test_staged_files_are_applied_before_the_read_back(session, sent, rw_engine):
    s = _setup(session)
    _switched(session, s, rw_engine)
    run = _start_and_tick(session, s)
    results.record_result(session, run.host_id, _result(run, **_rw(staged=4)))
    apply = _run(session, rekey.APPLY)
    assert str(apply.host_id) == str(s.target.storage_host_id)
    assert not _run(session, rekey.CHECK)
    results.record_result(session, apply.host_id, _result(apply, files=4, failed=0))
    assert _run(session, rekey.CHECK) is not None


def test_a_rerun_after_success_finds_everything_moved(session, sent, rw_engine):
    s = _setup(session)
    _switched(session, s, rw_engine)
    run = _start_and_tick(session, s)
    results.record_result(session, run.host_id, _result(run, **_rw(
        files=0, rewrapped=0, already_post_quantum=15)))  # fmt: skip
    assert _run(session, rekey.CHECK) is not None  # straight to the read-back


@pytest.mark.parametrize("keys, wrapping, unreadable, words", [
    ([PQ_ID, OLD_PQ_ID], "post-quantum", 0, "other than your backup key"),
    (None, "post-quantum", 0, rewrap.RESTATE_REWRAP_VERSION),
    ([PQ_ID], "mixed", 0, "post-quantum key"),
    ([PQ_ID], "post-quantum", 2, "post-quantum key"),
])  # fmt: skip
def test_the_move_is_not_proven_while_another_key_is_named(
    session, sent, rw_engine, keys, wrapping, unreadable, words
):
    s = _setup(session)
    _switched(session, s, rw_engine)
    run = _start_and_tick(session, s)
    results.record_result(session, run.host_id, _result(run, **REWRAPPED))
    du = _confirmed(session, s, keys, wrapping, unreadable)
    assert du.status == "failed" and words in du.message
    assert s.policy.rekey_checked_at is None
    assert rekey.state(session, s.policy)["state"] == rekey.CHECK_FAILED
    with pytest.raises(rekey.RekeyRefused):
        rekey.drop_undo(session, s.policy, "admin@example.com")  # journal kept
    assert not _run(session, rewrap.CONFIRM_CHECK)


def test_a_failed_metadata_check_keeps_the_journal(session, sent, rw_engine):
    s = _setup(session)
    _switched(session, s, rw_engine)
    run = _start_and_tick(session, s)
    results.record_result(session, run.host_id, _result(run, **REWRAPPED))
    _confirmed(session, s, [PQ_ID])
    meta = _run(session, rewrap.CONFIRM_CHECK)
    results.record_result(session, meta.host_id, _result(meta, status="failed"))
    assert s.policy.rekey_checked_at is None
    assert rekey.state(session, s.policy)["state"] == rekey.CHECK_FAILED


def test_no_storage_host_fails_the_confirmation_with_the_reason(
    session, sent, rw_engine
):
    s = _setup(session)
    _switched(session, s, rw_engine)
    s.target.storage_host_id = None
    session.commit()
    assert rewrap.queue_confirm(session, s.policy) is False
    run = _run(session, rewrap.CONFIRM_DU)
    assert run.status == "failed" and "storage host" in run.message


# --- the done test, alone -----------------------------------------------------


def test_only_the_tenant_key_id_proves_the_move():
    good = {"du": {"wrapping": "post-quantum", "unreadable_files": 0,
                   "keys": [{"id": PQ_ID.lower()}]}}  # fmt: skip
    assert rewrap.unproven(good, PQ_ID) is None
    assert rewrap.unproven(good, OLD_PQ_ID) == "keys"
    assert rewrap.unproven(good, None) == "keys"
    assert rewrap.unproven({"du": {"wrapping": "post-quantum", "unreadable_files": 0}},
                           PQ_ID) == "no_keys"  # fmt: skip
    assert rewrap.unproven("junk", PQ_ID) == "wrapping"
    assert rewrap.key_ids({"keys": ["", 3, PQ_ID]}) == {PQ_ID}


def test_without_a_tenant_switch_a_rekey_is_unchanged(session, sent, rw_engine):
    s = _setup(session)
    _pq_repo(session, s)
    assert not rewrap.wanted(s.policy) and rekey._rewrap(s.policy) == {}
    assert rewrap.explain(models.BackupRun(message="disk full"), {}) is False


# --- an off-site copy ---------------------------------------------------------


def test_a_replica_on_an_old_proxy_needs_a_newer_restate(session, sent, rw_engine):
    s = _setup(session)
    _switched(session, s, rw_engine)
    s.policy.storage_abilities = json.dumps(
        ["rekey_undo", "key_host_grant", rewrap.ABILITY, replica_rewrap.SOURCE_ABILITY]
    )
    s.policy.rekey_checked_at = jobs.now()
    session.commit()
    row = models.BackupReplica(
        policy_id=s.policy.id, target_id=s.target.id, repo_dir="web-copy",
        abilities=json.dumps([replica_rewrap.HOLDER_ABILITY]), config_version=1,
        prepared_at=jobs.now(), token_sha256="a" * 64, created_at=jobs.now(),
        updated_at=jobs.now(),
    )  # fmt: skip
    session.add(row)
    session.commit()
    assert replica_rewrap.unavailable(session, s.policy, row) == "replica_rewrap"
    detail = rekey_api._REPLICA_REFUSALS["replica_rewrap"][1]()
    assert rewrap.RESTATE_REWRAP_VERSION in detail
    assert replica_rewrap.fresh_unavailable(session, s.policy, row) is None
    row.abilities = json.dumps([replica_rewrap.HOLDER_ABILITY, rewrap.ABILITY])
    session.commit()
    assert replica_rewrap.unavailable(session, s.policy, row) is None


def test_a_replica_du_must_name_only_the_tenant_key(session, sent, rw_engine):
    s = _setup(session)
    _switched(session, s, rw_engine)
    stale = models.BackupRun(status="ok", result=json.dumps({"du": {
        "wrapping": "post-quantum", "unreadable_files": 0,
        "keys": [PQ_ID, OLD_PQ_ID]}}))  # fmt: skip
    assert not replica_rewrap._whole(s.policy, stale)
    assert replica_rewrap.wrapping(stale)["keys"] == sorted([PQ_ID, OLD_PQ_ID])
    moved = models.BackupRun(status="ok", result=json.dumps({"du": {
        "wrapping": "post-quantum", "unreadable_files": 0, "keys": [PQ_ID]}}))  # fmt: skip
    assert replica_rewrap._whole(s.policy, moved)
