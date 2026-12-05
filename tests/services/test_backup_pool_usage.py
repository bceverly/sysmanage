# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What a tenant holds on the operator's pool counts until it is gone (27.4).

Regression for the lab proof of 2026-12-04: deleting a host's backup policy
dropped its repository from usage metering, though the data stayed on the
pool -- usage read 0 while 162,928,242 bytes remained."""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from backend.api import backups as backups_api
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_moves as moves
from backend.services import backup_pool_usage as pool_usage
from backend.services import backup_quota as quota
from backend.services import backup_results as results
from tests.services.test_backup_quota import FakeEngine, _pool
from tests.services.test_backup_results import _host, _result
from tests.test_backups_api import MANAGER

NOW = datetime(2026, 12, 4, 22, 0)
LEFT = 162_928_242


@pytest.fixture(autouse=True)
def mt_engine():
    with patch.object(quota, "engine", return_value=FakeEngine()), patch.object(
        quota, "_mail"
    ):
        yield


def _second_host(session, s, size):
    """Another host of the tenant on the same pool target."""
    host = _host(session, fqdn="db.lab")
    policy = models.BackupPolicy(
        id=uuid.uuid4(), host_id=host.id, target_id=s.target.id, enabled=True,
        interval_hours=24, keep_last=14, check_interval_days=7, quiesce=False,
        config_version=1, host_acked_version=1, storage_acked_version=1,
        repository_bytes=size, created_at=NOW, updated_at=NOW,
    )  # fmt: skip
    session.add(policy)
    session.commit()
    return host, policy


def _used(session, s, at=NOW):
    quota.meter(session, at)
    return s.quota.used_bytes


def test_a_deleted_policys_repository_still_counts(session):
    s = _pool(session)
    s.policy.repository_bytes = LEFT
    session.commit()
    assert _used(session, s) == LEFT
    backups_api.delete_policy(str(s.host.id), session, MANAGER)
    assert session.query(models.BackupPolicy).count() == 0
    assert _used(session, s, NOW + timedelta(minutes=5)) == LEFT  # was 0
    assert quota.usage_bytes(session, [s.target.id]) == LEFT


def test_a_host_deleted_outright_still_counts_once_metered(session):
    s = _pool(session)
    s.policy.repository_bytes = LEFT
    session.commit()
    _used(session, s)  # a pass meters it
    session.query(models.BackupPolicy).delete()
    session.query(models.Host).filter(models.Host.id == s.host.id).delete()
    session.commit()
    assert _used(session, s, NOW + timedelta(minutes=5)) == LEFT


def test_it_stops_counting_once_the_storage_host_no_longer_lists_it(session):
    s = _pool(session)
    s.policy.repository_bytes = LEFT
    session.commit()
    left = jobs.repo_dir(s.host)
    backups_api.delete_policy(str(s.host.id), session, MANAGER)
    db_host, other = _second_host(session, s, 1000)
    mine = jobs.repo_dir(db_host)
    run = models.BackupRun(
        id=uuid.uuid4(), policy_id=other.id, host_id=s.nas.id, action="du",
        status="running", queued_at=NOW,
    )  # fmt: skip
    session.add(run)
    session.flush()
    payload = _result(run, du={"bytes": 1000})
    payload["storage_audit"] = []
    payload["storage_entries"] = [mine, left]
    results.record_result(session, s.nas.id, payload)
    assert _used(session, s) == 1000 + LEFT  # still there
    assert pool_usage.reconcile_listing(session, run, other, [mine]) == 1
    assert _used(session, s, NOW + timedelta(minutes=5)) == 1000  # destroyed
    # Listed again (a remount), it counts again.
    pool_usage.reconcile_listing(session, run, other, [mine, left])
    assert _used(session, s, NOW + timedelta(minutes=10)) == 1000 + LEFT


def test_a_listing_without_the_reporters_own_repository_is_ignored(session):
    s = _pool(session)
    s.policy.repository_bytes = LEFT
    session.commit()
    backups_api.delete_policy(str(s.host.id), session, MANAGER)
    _host_row, other = _second_host(session, s, 1000)
    session.add(models.BackupSnapshot(
        id=uuid.uuid4(), policy_id=other.id, host_id=other.host_id,
        name="20261204T215042Z", signed=False, seen_at=NOW,
    ))  # fmt: skip
    run = models.BackupRun(
        id=uuid.uuid4(), policy_id=other.id, host_id=s.nas.id, action="du",
        status="ok", queued_at=NOW,
    )  # fmt: skip
    session.add(run)
    session.flush()
    assert pool_usage.reconcile_listing(session, run, other, []) == 0
    assert pool_usage.reconcile_listing(session, run, other, ["x" * 300]) == 0
    assert _used(session, s) == 1000 + LEFT
    # Only the storage host of that target is believed.
    run.host_id = other.host_id
    assert pool_usage.reconcile_listing(session, run, other, ["db"]) == 0


def test_the_repository_before_encryption_still_counts(session):
    s = _pool(session)
    s.policy.repository_bytes = 138_154_077
    session.commit()
    assert _used(session, s) == 138_154_077
    old = jobs.repo_dir(s.host)
    s.policy.previous_repository_dir = old
    s.policy.repository_dir = old + "-enc"
    s.policy.repository_bytes = 67
    session.commit()
    assert _used(session, s, NOW + timedelta(minutes=5)) == 138_154_077 + 67


def test_a_moves_old_repository_counts_until_it_is_retired(session):
    s = _pool(session)
    s.policy.repository_bytes = LEFT
    session.commit()
    _used(session, s)
    own = models.BackupTarget(
        id=uuid.uuid4(), name="own NAS", host_mount_point="/mnt/own",
        created_at=NOW, updated_at=NOW,
    )  # fmt: skip
    session.add(own)
    session.flush()
    row = models.BackupMove(
        id=uuid.uuid4(), policy_id=s.policy.id, target_id=own.id,
        from_target_id=s.target.id, repo_dir=jobs.repo_dir(s.host),
        status=moves.RETIRING, switched_at=NOW, created_at=NOW, updated_at=NOW,
    )  # fmt: skip
    session.add(row)
    s.policy.target_id = own.id  # switched
    session.commit()
    assert _used(session, s, NOW + timedelta(minutes=5)) == LEFT
    run = models.BackupRun(
        id=uuid.uuid4(), policy_id=s.policy.id, host_id=s.nas.id,
        action=moves.RETIRE, status="ok", queued_at=NOW,
    )  # fmt: skip
    moves._after_retire(row, run)
    assert row.status == moves.RETIRED
    assert _used(session, s, NOW + timedelta(minutes=10)) == 0


def test_a_recreated_policy_is_not_counted_twice(session):
    s = _pool(session)
    s.policy.repository_bytes = LEFT
    session.commit()
    backups_api.delete_policy(str(s.host.id), session, MANAGER)
    again = models.BackupPolicy(
        id=uuid.uuid4(), host_id=s.host.id, target_id=s.target.id, enabled=True,
        interval_hours=24, keep_last=14, check_interval_days=7, quiesce=False,
        config_version=1, host_acked_version=0, storage_acked_version=0,
        created_at=NOW, updated_at=NOW,
    )  # fmt: skip
    session.add(again)
    session.commit()
    assert _used(session, s) == LEFT  # unsized yet: its old size
    again.repository_bytes = LEFT + 10
    session.commit()
    assert _used(session, s, NOW + timedelta(minutes=5)) == LEFT + 10
