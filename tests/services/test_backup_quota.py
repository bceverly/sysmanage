# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A tenant's quota on the operator's backup storage pool (ROADMAP 27.4):
usage metered from the repository usage report, the day's sample kept for
billing, a warning at the alert percent, a grace period over quota, and then
NEW captures blocked loudly -- never a restore, a browse, a key release or
a snapshot already taken.  The plan's minimum retention is honored by every
prune, and the pool target's paths are the operator's."""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.api import backups as backups_api
from backend.api import backups_targets as targets_api
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_quota as quota
from backend.services import backup_tick as tick
from backend.services import backup_views as views
from tests.services.test_backup_results import _setup
from tests.test_backups_api import MANAGER, _status

NOW = datetime(2026, 12, 1, 3, 0)
GB = 1_000_000_000
POOL = uuid.uuid4()


class FakeEngine:
    """The multitenancy engine's quota decisions, as the OSS server asks."""

    @staticmethod
    def backup_quota_state(used, quota_bytes, alert, grace, over_since, now):
        out = {"state": "ok", "percent": None, "over_since": None, "blocks_at": None}
        if used is None:
            return dict(out, state="unknown")
        if not quota_bytes:
            return out
        out["percent"] = round(100.0 * used / quota_bytes, 1)
        if used > quota_bytes:
            since = over_since or now
            blocks = since + timedelta(days=grace)
            return dict(out, over_since=since, blocks_at=blocks,
                        state="blocked" if now >= blocks else "over")  # fmt: skip
        if used * 100 >= quota_bytes * alert:
            out["state"] = "near"
        return out

    @staticmethod
    def backup_capture_blocked(state):
        return state.get("state") == "blocked"


@pytest.fixture(autouse=True)
def no_mail():
    """Never e-mail anyone from a test (this machine's e-mail may be on)."""
    with patch.object(quota, "_mail") as mail:
        yield mail


@pytest.fixture
def mt_engine():
    with patch.object(quota, "engine", return_value=FakeEngine()):
        yield


def _pool(session, used_gb=None, quota_gb=100, keep=None, over_since=None):
    """``_setup``'s host on a pool target with a quota row."""
    s = _setup(session)
    s.target.pool_id = POOL
    s.target.storage_path = "/srv/backups/acme"
    s.policy.repository_bytes = None if used_gb is None else int(used_gb * GB)
    row = models.BackupQuota(
        id=uuid.uuid4(), pool_id=POOL, quota_bytes=quota_gb * GB, min_keep_last=keep,
        alert_percent=90, grace_days=7, over_since=over_since,
        used_bytes=s.policy.repository_bytes, created_at=NOW, updated_at=NOW,
    )  # fmt: skip
    session.add(row)
    session.commit()
    s.quota = row
    return s


def test_usage_counts_only_the_pool_targets(session):
    s = _pool(session, used_gb=40)
    own = models.BackupTarget(
        id=uuid.uuid4(), name="own NAS", host_mount_point="/mnt/own",
        created_at=NOW, updated_at=NOW,
    )  # fmt: skip
    session.add(own)
    session.flush()
    other = _setup(session)  # a second host on the tenant's own storage
    other.policy.target_id = own.id
    other.policy.repository_bytes = 500 * GB
    session.commit()
    assert quota.usage_bytes(session, [s.target.id]) == 40 * GB
    assert quota.usage_bytes(session, []) == 0


def test_nothing_is_enforced_without_the_engine(session):
    s = _pool(session, used_gb=150)
    assert quota.meter(session, NOW) is None
    assert quota.captures_blocked(session, s.policy, NOW) is False
    assert quota.view(session, s.target)["state"] is None


def test_metering_keeps_a_daily_peak_for_billing(session, mt_engine):
    s = _pool(session, used_gb=50)
    assert quota.meter(session, NOW) == "ok"
    s.policy.repository_bytes = 60 * GB
    quota.meter(session, NOW + timedelta(hours=1))
    s.policy.repository_bytes = 55 * GB
    quota.meter(session, NOW + timedelta(hours=2))
    sample = session.query(models.BackupUsageSample).one()
    assert (sample.day, sample.peak_bytes, sample.last_bytes) == (
        "2026-12-01",
        60 * GB,
        55 * GB,
    )
    assert sample.quota_bytes == 100 * GB and sample.pool_id == POOL
    assert s.quota.used_bytes == 55 * GB and s.quota.metered_at is not None


def test_near_over_and_blocked_are_announced_once_each(session, mt_engine, no_mail):
    s = _pool(session, used_gb=92)
    with patch("backend.services.audit_service.AuditService.log") as audit:
        assert quota.meter(session, NOW) == "near"
        assert quota.meter(session, NOW) == "near"  # said once
        s.policy.repository_bytes = 120 * GB
        assert quota.meter(session, NOW) == "over"
        assert s.quota.over_since == NOW
        assert quota.meter(session, NOW + timedelta(days=7)) == "blocked"
        s.policy.repository_bytes = 80 * GB  # pruned under the quota
        assert quota.meter(session, NOW + timedelta(days=8)) == "ok"
    # _mail gets a composer, called once per reader language: (subject, body).
    subjects = [call.args[1]()[0] for call in no_mail.call_args_list]
    assert subjects == [
        "Backup storage nearly full",
        "Backup storage over quota",
        "New backups blocked: backup storage over quota",
        "Backup storage back within quota",
    ]
    assert [c.kwargs["description"] for c in audit.call_args_list] == [
        "Backup quota near",
        "Backup quota over",
        "Backup quota blocked",
        "Backup quota ok",
    ]
    assert s.quota.over_since is None  # the next time over starts a new grace


def test_the_blocked_mail_promises_restores(session, mt_engine):
    state = {"state": "blocked", "blocks_at": NOW}
    _subject, body = quota._messages(state, "120.0 GB", "100.0 GB")
    assert "new backups are blocked" in body and "Restores" in body
    assert "120.0 GB" in body and "100.0 GB" in body


def test_only_new_captures_of_pool_hosts_are_blocked(session, mt_engine):
    s = _pool(session, used_gb=120, over_since=NOW - timedelta(days=8))
    quota.meter(session, NOW)
    assert quota.captures_blocked(session, s.policy, NOW) is True
    own = _setup(session)  # the tenant's own storage: no quota applies
    assert quota.captures_blocked(session, own.policy, NOW) is False


def test_the_scheduler_holds_a_blocked_capture(session, mt_engine):
    s = _pool(session, used_gb=120, over_since=NOW - timedelta(days=8))
    with patch.object(jobs, "queue_run") as queued, patch.object(
        quota, "encrypt_first", return_value=False
    ):
        assert tick._maybe_capture(session, s.policy, s.target, s.host, NOW) is False
    queued.assert_not_called()


def test_inside_the_grace_period_captures_go_on(session, mt_engine):
    s = _pool(session, used_gb=120, over_since=NOW - timedelta(days=2))
    assert quota.captures_blocked(session, s.policy, NOW) is False


def test_a_blocked_back_up_now_is_dropped_loudly(session, mt_engine):
    s = _pool(session, used_gb=120, over_since=NOW - timedelta(days=8))
    s.policy.capture_requested_at = NOW
    session.commit()
    with patch.object(jobs, "queue_run") as queued:
        assert tick._start_requested_on(session, s.target, "me") == 0
    queued.assert_not_called()
    assert s.policy.capture_requested_at is None


@pytest.mark.asyncio
async def test_back_up_now_is_refused_but_storage_jobs_are_not(session, mt_engine):
    s = _pool(session, used_gb=120, over_since=NOW - timedelta(days=8))
    with patch.object(quota.jobs, "now", return_value=NOW), patch.object(
        backups_api.jobs, "equipped", return_value=(True, None)
    ):
        code = await _status(lambda: backups_api.backup_now(
            str(s.host.id), backups_api.RunBody(action="capture"), session, MANAGER,
        ))  # fmt: skip
        assert code == 409
        assert backups_api._bulk_skip_reason(session, s.host) == "over_quota"
        # Never hold safety hostage: a check of what is already there runs.
        with patch.object(backups_api.jobs, "queue_run") as queued:
            queued.return_value = MagicMock(id=uuid.uuid4())
            with patch.object(backups_api.views, "run_dict", return_value={}):
                backups_api.backup_now(
                    str(s.host.id), backups_api.RunBody(action="check"), session,
                    MANAGER,
                )  # fmt: skip
        queued.assert_called_once()


def test_every_prune_keeps_the_plans_minimum(session):
    s = _pool(session, keep=30)
    s.policy.keep_last = 7
    assert jobs.prune_keep(s.policy)["keep_last"] == 30  # with or without engine
    s.policy.keep_last = 60
    assert jobs.prune_keep(s.policy)["keep_last"] == 60
    own = _setup(session)
    own.policy.keep_last = 3
    assert jobs.prune_keep(own.policy)["keep_last"] == 3


@pytest.mark.asyncio
async def test_snapshots_to_keep_cannot_go_below_the_plan(session):
    s = _pool(session, keep=30)
    assert await _status(lambda: quota.refuse_below_floor(session, s.target, 7)) == 409
    quota.refuse_below_floor(session, s.target, 30)
    quota.refuse_below_floor(session, _setup(session).target, 1)  # own storage


@pytest.mark.asyncio
async def test_the_pool_targets_paths_are_the_operators(session):
    s = _pool(session)
    body = targets_api.TargetBody(
        name="renamed", host_mount_point=s.target.host_mount_point,
        storage_path=s.target.storage_path, storage_host_id=str(s.nas.id),
    )  # fmt: skip
    quota.refuse_pool_edit(s.target, body)  # a new name or storage host: fine
    moved = body.model_copy(update={"storage_path": "/srv/backups/other-tenant"})
    assert await _status(lambda: quota.refuse_pool_edit(s.target, moved)) == 409
    assert await _status(lambda: targets_api.update_target(
        str(s.target.id), moved, session, MANAGER)) == 409  # fmt: skip
    assert await _status(lambda: targets_api.delete_target(
        str(s.target.id), session, MANAGER)) == 409  # fmt: skip


def test_the_card_shows_the_quota_and_a_blocked_target_is_a_problem(session, mt_engine):
    s = _pool(session, used_gb=120, over_since=NOW - timedelta(days=8))
    with patch.object(quota.jobs, "now", return_value=NOW):
        data = views.target_dict(s.target, session)
    assert data["pool_id"] == str(POOL)
    assert data["quota"]["state"] == "blocked" and data["quota"]["percent"] == 120.0
    assert data["warnings"][0] == "quota_blocked" and data["problem"] is True
    own = _setup(session)
    mine = views.target_dict(own.target, session)
    assert mine["quota"] is None and "quota_blocked" not in mine["warnings"]


def test_a_first_backup_on_a_pool_is_encrypted_first(session):
    s = _pool(session)
    backup_engine = SimpleNamespace(enable_encryption=MagicMock())

    def encrypt(db, policy, host):
        policy.encrypt_public_key = "KEY"
        policy.previous_repository_dir = "web-01-lab-example-1234"

    backup_engine.enable_encryption.side_effect = encrypt
    with patch.object(tick, "_encryption_engine", return_value=backup_engine):
        assert quota.encrypt_first(session, s.policy, s.host) is True
        assert s.policy.previous_repository_dir is None  # nothing to keep
        assert quota.encrypt_first(session, s.policy, s.host) is False  # once
    own = _setup(session)
    with patch.object(tick, "_encryption_engine", return_value=backup_engine):
        assert quota.encrypt_first(session, own.policy, own.host) is False
    with patch.object(tick, "_encryption_engine", return_value=None):
        other = _pool(session)
        assert quota.encrypt_first(session, other.policy, other.host) is False
    # OpenBAO down: the first capture waits rather than go out in the clear.
    broken = SimpleNamespace(enable_encryption=MagicMock(side_effect=OSError("down")))
    with patch.object(tick, "_encryption_engine", return_value=broken):
        assert quota.encrypt_first(session, other.policy, other.host) is True
        assert not other.policy.encrypt_public_key


def _encrypting_engine():
    def encrypt(db, policy, host):
        policy.encrypt_public_key = "KEY"

    return SimpleNamespace(enable_encryption=MagicMock(side_effect=encrypt))


def test_a_requested_back_up_now_on_a_pool_waits_for_encryption(session):
    """Found in the 27.4 lab proof (2026-12-02): the requested-capture path
    started a pool host's first backup in the clear."""
    s = _pool(session)
    s.policy.capture_requested_at = NOW
    session.commit()
    engine = _encrypting_engine()
    with patch.object(tick, "_encryption_engine", return_value=engine), patch.object(
        jobs, "queue_run"
    ) as queued:
        assert tick._start_requested_on(session, s.target, "me") == 0
        queued.assert_not_called()
        assert s.policy.encrypt_public_key == "KEY"
        assert s.policy.capture_requested_at == NOW  # kept: starts later
        assert tick._start_requested_on(session, s.target, "me") == 1  # encrypted
    queued.assert_called_once()
    assert s.policy.capture_requested_at is None


@pytest.mark.asyncio
async def test_back_up_now_on_a_pool_encrypts_before_the_first_capture(session):
    """Found in the 27.4 lab proof (2026-12-02): Back up now queued a pool
    host's first capture unencrypted, skipping encrypt-first."""
    s = _pool(session)
    engine = _encrypting_engine()
    with patch.object(tick, "_encryption_engine", return_value=engine), patch.object(
        backups_api.jobs, "equipped", return_value=(True, None)
    ), patch.object(backups_api.jobs, "queue_run") as queued:
        out = backups_api.backup_now(
            str(s.host.id), backups_api.RunBody(action="capture"), session, MANAGER
        )
    queued.assert_not_called()
    assert out["status"] == "waiting" and out["reason"] == "encrypt_first"
    assert s.policy.encrypt_public_key == "KEY"
    assert s.policy.capture_requested_at is not None
    # The tenant's own storage (no pool): Back up now runs at once, as ever.
    own = _setup(session)
    with patch.object(tick, "_encryption_engine", return_value=engine), patch.object(
        backups_api.jobs, "equipped", return_value=(True, None)
    ), patch.object(backups_api.jobs, "queue_run") as queued, patch.object(
        backups_api.views, "run_dict", return_value={"status": "queued"}
    ):
        queued.return_value = MagicMock(id=uuid.uuid4())
        backups_api.backup_now(
            str(own.host.id), backups_api.RunBody(action="capture"), session, MANAGER
        )
    queued.assert_called_once()
    assert not own.policy.encrypt_public_key
