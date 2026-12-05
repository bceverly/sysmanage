# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Which job files a backup job runs with (27.4 lab proof, 2026-12-04).

Regressions for three findings:

* a tenant blocked over its quota lowered Snapshots to keep and no prune ran,
  since a prune followed only a capture;
* the first capture after a pool host's key was made started before the
  encrypted job files reached the host and before the new repository was
  prepared;
* Back up now right after encryption was turned on ran the OLD job files, and
  the catalog recorded the unencrypted snapshot as encrypted.
"""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import json
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from backend.api import backups as backups_api
from backend.persistence import models
from backend.services import backup_job_files as job_files
from backend.services import backup_jobs as jobs
from backend.services import backup_quota as quota
from backend.services import backup_results as results
from backend.services import backup_tick as tick
from tests.services.test_backup_quota import FakeEngine, _pool
from tests.services.test_backup_results import _result, _setup
from tests.test_backups_api import MANAGER

NOW = datetime(2026, 12, 4, 21, 50)


@pytest.fixture(autouse=True)
def no_mail():
    with patch.object(quota, "_mail"):
        yield


@pytest.fixture
def mt_engine():
    with patch.object(quota, "engine", return_value=FakeEngine()):
        yield


@pytest.fixture
def sent():
    calls = []

    def fake(_db, host_id, command_type, parameters):
        calls.append(
            (str(host_id), getattr(command_type, "value", command_type), parameters)
        )
        return str(uuid.uuid4())

    with patch.object(jobs.config_mgmt_dispatch, "queue_command", side_effect=fake):
        yield calls


def _actions(sent):
    return [p.get("action") or p.get("role") for _h, _c, p in sent]


def _run(session, policy, host_id, action, status="ok", at=NOW, record=None):
    run = models.BackupRun(
        id=uuid.uuid4(), policy_id=policy.id, host_id=host_id, action=action,
        status=status, queued_at=at, finished_at=at,
        parameters=json.dumps(record or {}),
    )  # fmt: skip
    session.add(run)
    session.flush()
    return run


# --- 1. A blocked tenant frees space by itself --------------------------------


def _blocked_after_lowering_keep(session):
    """mtlab-d: over its quota with grace 0, Snapshots to keep 4 -> 2."""
    s = _pool(session, used_gb=542, quota_gb=400, keep=2,
              over_since=NOW - timedelta(minutes=5))  # fmt: skip
    s.quota.grace_days = 0
    s.policy.keep_last = 4
    _run(session, s.policy, s.host.id, "capture", at=NOW - timedelta(minutes=20))
    _run(session, s.policy, s.nas.id, "prune", at=NOW - timedelta(minutes=19),
         record={"keep": jobs.prune_keep(s.policy)})  # fmt: skip
    _run(session, s.policy, s.nas.id, "check", at=NOW - timedelta(minutes=18))
    s.policy.keep_last = 2
    s.policy.config_version = 2
    s.policy.host_acked_version = s.policy.storage_acked_version = 2
    session.commit()
    return s


def test_a_blocked_tenant_that_lowers_snapshots_to_keep_gets_a_prune(
    session, mt_engine, sent
):
    s = _blocked_after_lowering_keep(session)
    with patch.object(quota.jobs, "now", return_value=NOW):
        tick.reconcile(session, NOW)
    assert quota.captures_blocked(session, s.policy, NOW) is True
    assert "capture" not in _actions(sent)
    assert _actions(sent) == ["prune"]
    prune = (
        session.query(models.BackupRun).filter_by(action="prune", status="queued").one()
    )
    assert json.loads(prune.parameters)["keep"] == {"keep_last": 2}
    # The prune frees the snapshot holding the big file; du sizes what is
    # left, and the next pass lifts the block on its own.
    results.record_result(session, s.nas.id, _result(prune, pruned=["a", "b"]))
    du = session.query(models.BackupRun).filter_by(action="du", status="queued").one()
    results.record_result(session, s.nas.id, _result(du, du={"bytes": 162 * 10**9}))
    with patch.object(quota.logger, "log") as log:
        assert quota.meter(session, NOW + timedelta(minutes=5)) == "ok"
    assert "blocked" in log.call_args.args[2] and log.call_args.args[3] == "ok"
    assert (
        quota.captures_blocked(session, s.policy, NOW + timedelta(minutes=5)) is False
    )


def test_new_keep_rules_wait_for_the_storage_host_then_prune_once(session):
    s = _blocked_after_lowering_keep(session)
    s.policy.storage_acked_version = 1  # the new rules are not there yet
    assert job_files.retention_changed(session, s.policy) is False
    s.policy.storage_acked_version = 2
    assert job_files.retention_changed(session, s.policy) is True
    _run(session, s.policy, s.nas.id, "prune", at=NOW,
         record={"keep": jobs.prune_keep(s.policy)})  # fmt: skip
    assert job_files.retention_changed(session, s.policy) is False


def test_a_prune_from_before_records_is_taken_as_current(session):
    s = _setup(session)
    _run(session, s.policy, s.nas.id, "prune", at=NOW)
    s.policy.keep_last = 3
    assert job_files.retention_changed(session, s.policy) is False


def test_a_blocked_tenant_prunes_once_an_interval_without_a_capture(session, mt_engine):
    s = _pool(session, used_gb=500, quota_gb=400,
              over_since=NOW - timedelta(days=8))  # fmt: skip
    quota.meter(session, NOW)
    _run(session, s.policy, s.host.id, "capture", at=NOW - timedelta(days=2))
    _run(session, s.policy, s.nas.id, "prune", at=NOW - timedelta(hours=2),
         record={"keep": jobs.prune_keep(s.policy)})  # fmt: skip
    _run(session, s.policy, s.nas.id, "check", at=NOW - timedelta(hours=2))
    assert tick._upkeep_action(session, s.policy, s.target, NOW) is None
    later = NOW + timedelta(hours=23)
    assert tick._upkeep_action(session, s.policy, s.target, later) == "prune"


def test_a_prune_records_the_keep_rules_it_ran_with(session, sent):
    s = _setup(session)
    run = jobs.queue_run(session, s.policy, s.nas.id, "prune")
    assert json.loads(run.parameters)["keep"] == {"keep_last": 14}
    assert "keep" not in sent[0][2]  # kept on the run, never sent
    s.policy.config_version = 2  # the storage host has not got the change yet
    run = jobs.queue_run(session, s.policy, s.nas.id, "prune")
    assert json.loads(run.parameters)["keep"] == job_files.STALE


# --- 2. The first capture waits for the encrypted job files and repository ----


def _just_encrypted(session):
    """mtlab-d at 21:48:40: the key made, the job files not yet sent."""
    s = _setup(session)
    _run(session, s.policy, s.nas.id, "prepare", at=NOW - timedelta(minutes=3))
    _run(session, s.policy, s.host.id, "capture", at=NOW - timedelta(days=2))
    s.policy.encrypt_public_key = "KEY"
    s.policy.repository_dir = "web-01-enc"
    s.policy.encrypted_at = NOW - timedelta(minutes=1)
    s.policy.config_version = 2  # enable_encryption bumps it
    session.commit()
    return s


def test_the_first_capture_waits_for_current_job_files_and_its_repository(session):
    s = _just_encrypted(session)
    with patch.object(jobs, "queue_run") as queued:
        assert tick._maybe_capture(session, s.policy, s.target, s.host, NOW) is False
        assert job_files.capture_hold(session, s.policy) == job_files.JOB_FILES
        s.policy.storage_acked_version = 2
        assert job_files.capture_hold(session, s.policy) == job_files.JOB_FILES
        s.policy.host_acked_version = 2  # job files in, repository not prepared
        assert job_files.capture_hold(session, s.policy) == job_files.REPOSITORY
        assert tick._maybe_capture(session, s.policy, s.target, s.host, NOW) is False
        queued.assert_not_called()
        _run(session, s.policy, s.nas.id, "prepare", at=NOW)  # the new one
        assert job_files.capture_hold(session, s.policy) is None
        assert tick._maybe_capture(session, s.policy, s.target, s.host, NOW) is True
    queued.assert_called_once()


def test_a_storage_host_that_cannot_be_told_holds_nothing_back(session):
    s = _setup(session)
    s.policy.config_version = s.policy.host_acked_version = 2
    assert job_files.capture_hold(session, s.policy) == job_files.STORAGE_JOB_FILES
    s.nas.active = False
    assert job_files.capture_hold(session, s.policy) is None


# --- 3. Back up now with stale job files; the catalog records the truth -------


def test_back_up_now_waits_for_the_current_job_files_then_starts(session, sent):
    s = _setup(session)
    s.policy.config_version = 2  # encryption turned on by hand a moment ago
    session.commit()
    with patch.object(backups_api.jobs, "equipped", return_value=(True, None)):
        out = backups_api.backup_now(
            str(s.host.id), backups_api.RunBody(action="capture"), session, MANAGER
        )
    assert out["status"] == "waiting" and out["reason"] == job_files.JOB_FILES
    assert s.policy.capture_requested_at is not None
    assert "capture" not in _actions(sent)
    assert sorted(_actions(sent)) == ["host", "storage"]  # the job files, now
    configures = {
        json.loads(r.parameters)["role"]: r
        for r in session.query(models.BackupRun).filter_by(action="configure")
    }
    for role in ("storage", "host"):  # the host's acknowledgment starts it
        results.record_command_result(
            session, {"command_id": configures[role].command_id, "success": True}
        )
    assert _actions(sent)[-1] == "capture"
    assert s.policy.capture_requested_at is None


def test_a_capture_records_the_job_files_it_was_sent_with(session, sent):
    s = _just_encrypted(session)
    run = jobs.queue_run(session, s.policy, s.host.id, "capture")
    assert json.loads(run.parameters)["job_files"] == {
        "version": 1, "repository_dir": "web-01-enc", "encrypted": True,
    }  # fmt: skip
    assert "job_files" not in sent[0][2]


def _stale_capture(session, record, job=None):
    """mtlab-e: encryption on, the capture ran the old job files."""
    s = _setup(session)
    old = jobs.repo_dir(s.host)
    s.policy.previous_repository_dir = old
    s.policy.repository_dir = old + "-enc"
    s.policy.encrypt_public_key = "KEY"
    s.policy.repository_bytes = 67
    run = _run(session, s.policy, s.host.id, "capture", status="running",
               record=record)  # fmt: skip
    payload = _result(run, snapshot="x::20261204T214901Z", repository_bytes=138154077)
    if job is not None:
        payload["job"] = job
    results.record_result(session, s.host.id, payload)
    snap = session.query(models.BackupSnapshot).one()
    return s, snap


def test_a_capture_with_older_job_files_is_not_recorded_as_encrypted(session, sent):
    s, snap = _stale_capture(
        session, {"job_files": {"repository_dir": None, "encrypted": False}}
    )
    assert snap.repository_dir is None  # the default, plain repository
    assert jobs.snapshot_repository(snap, s.policy, s.host) == jobs.PREVIOUS
    assert s.policy.repository_bytes == 67  # not the old repository's size


def test_the_agents_report_of_its_job_file_wins(session, sent):
    s, snap = _stale_capture(
        session,
        {"job_files": {"repository_dir": "web-enc", "encrypted": True}},
        job={"repo_dir": "web-01.lab.example-stale", "encrypted": False},
    )
    assert snap.repository_dir == "web-01.lab.example-stale"
    assert jobs.snapshot_repository(snap, s.policy, s.host) is None
    assert json.loads(session.query(models.BackupRun).filter_by(
        action="capture").one().result)["job"]["encrypted"] is False  # fmt: skip


def test_a_current_capture_is_recorded_in_the_current_repository(session, sent):
    s = _setup(session)
    s.policy.repository_dir = "web-enc"
    s.policy.encrypt_public_key = "KEY"
    run = jobs.queue_run(session, s.policy, s.host.id, "capture")
    results.record_result(session, s.host.id, _result(
        run, snapshot="20261204T215042Z", repository_bytes=500))  # fmt: skip
    snap = session.query(models.BackupSnapshot).one()
    assert snap.repository_dir == "web-enc" and s.policy.repository_bytes == 500
    assert jobs.snapshot_repository(snap, s.policy, s.host) == jobs.CURRENT
