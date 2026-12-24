# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The backup scheduler tick (ROADMAP Phase 24, Community).

Every five minutes, in every host database, for each enabled policy on an
approved, active host whose agent can run backups:

1. job files -- (re)send ``backup_configure`` to the host and to the storage
   host until each has acknowledged the policy's ``config_version``;
2. capture -- a host's first scheduled one only once restate's estimate
   says it fits the target's free space (``backup_first_fit``); then, when
   due: ``interval_hours`` after the last good capture
   (sooner after a failure, later after ``busy``), inside the policy's UTC
   window when it has one, spread across the hour by ``host_offset`` so a
   fleet does not start at once, and never more than the target's
   ``max_concurrent`` captures at a time -- and only once the host (and the
   storage host) have accepted the CURRENT job files and the repository is
   ready (``backup_job_files``);
3. storage upkeep, on the storage host only: finish a seal-then-prune a
   capture's result could not queue, prune after new keep rules and while
   captures are blocked over a quota, and ``check`` every
   ``check_interval_days``;
4. with Pro+ backup_engine, rotate the encryption keys that are due;
5. with Pro+ backup_engine, a full-read verification on the host every
   ``verify_interval_days`` (``backup_verify``);
6. iCloud Photos to local on the storage host (``cloud_backup_tick``);
7. with Pro+ backup_engine, the off-site cloud copy's uploads
   (``backup_offsite_runs``).

Runs that got no result twelve hours after their command was sent are
marked failed and logged; a run a maintenance window holds is waiting, not
stuck.
No target, or no equipped host, is a clean no-op.  Community: always runs.
"""

import asyncio
import json
import logging
from datetime import datetime, timedelta
from typing import List, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.persistence.partitions import iter_host_databases
from backend.persistence.tenant_context import get_active_tenant, tenant_scope
from backend.services import backup_first_fit as first_fit
from backend.services import backup_escrow
from backend.services import backup_job_files as job_files
from backend.services import backup_jobs as jobs
from backend.services import backup_proxy
from backend.services import backup_quota as quota
from backend.services import tenant_key_vault
from backend.services import backup_reach as reach
from backend.services import backup_rekey
from backend.services import backup_signing
from backend.services import backup_moves
from backend.services import backup_replicas
from backend.services import backup_tag_policies as tag_policies
from backend.services import backup_verify as verify
from backend.services import cloud_backup_jobs as cloud_jobs
from backend.services import cloud_backup_tick as cloud_tick
from backend.services import queue_clock
from backend.startup.leadership import singleton_task
from backend.startup.tick_runner import run_periodic
from backend.utils.host_spread import host_offset
from backend.websocket.queue_enums import QueueStatus

logger = logging.getLogger(__name__)

# Queue states that mean "this command will never be delivered".
UNDELIVERED = (QueueStatus.FAILED, QueueStatus.EXPIRED)

TICK_INTERVAL_SECONDS = 300
ERROR_BACKOFF_SECONDS = 60
STUCK_AFTER = timedelta(hours=12)
# A run that reports progress is stuck only once it falls silent this long
# (a first capture of a big disk over a slow link runs past twelve hours:
# x13s, 487 GB at about 7 MB/s, failed at 12 h while still reporting,
# 2026-12-04).
SILENT_AFTER = timedelta(hours=3)
BUSY_RETRY = timedelta(minutes=30)
FAILED_RETRY = timedelta(hours=1)
# A protect that left files unprotected runs again: right after a capture the
# host's NFS client can still hold its newest files (NFSv4 delegations), and
# the storage host's immutable flag is refused until it lets them go
# (production, nextcloud, 2026-10-29: 121 of 7,224 files).  A few tries, a
# few minutes apart; after that it stays failed, loudly.
PROTECT_RETRY = timedelta(minutes=5)
PROTECT_TRIES = 3
# Reach checks asked for per pass (each is one short TCP connection on the
# host; a new fleet is covered over a few passes, then once a day each).
REACH_CHECKS_PER_TICK = 200
WINDOW_HOURS = 6

_TASK: Optional[asyncio.Task] = None


def _last_heard(run: models.BackupRun) -> Optional[datetime]:
    """When the server last stored progress for the run (its own clock, so a
    host whose clock runs ahead cannot keep a dead run open)."""
    try:
        heard = json.loads(run.progress or "{}").get("heard_at")
        return datetime.fromisoformat(heard) if heard else None
    except (AttributeError, TypeError, ValueError):
        return None


def _why_stuck(run: models.BackupRun, sent, now: datetime) -> Optional[str]:
    heard = _last_heard(run)
    if heard is not None:  # it reports: stuck once it falls silent
        return "no progress for 3 hours" if now - heard > SILENT_AFTER else None
    started = queue_clock.clock_start(sent.get(str(run.command_id)), run.queued_at)
    if started is not None and started < now - STUCK_AFTER:
        return "no result within 12 hours"
    return None


def fail_stuck(db: Session, now: datetime) -> int:
    """Close runs no result will ever answer, loudly.

    The twelve hours count from when the command was SENT: a run held by
    the host's maintenance window, or waiting for its agent to come back,
    is not stuck -- failing it queued a second one, and the host got both
    when the window opened (services/queue_clock.py).  A run that reports
    progress is stuck only once it has been silent for SILENT_AFTER."""
    candidates = (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.status.in_(jobs.PENDING),
            models.BackupRun.queued_at < now - SILENT_AFTER,
        )
        .all()
    )
    sent = queue_clock.deliveries(db, [run.command_id for run in candidates])
    closed = 0
    for run in candidates:
        why = _why_stuck(run, sent, now)
        if why is None:
            continue
        run.status = "failed"
        run.finished_at = now
        run.message = why
        closed += 1
        logger.error(
            "Backup %s run %s for policy %s on host %s: %s; marked failed",
            run.action,
            run.id,
            run.policy_id,
            run.host_id,
            why,
        )
    return closed


def fail_undeliverable(db: Session, now: datetime) -> int:
    """Close runs whose command the queue gave up delivering.

    The queue retries a command that is not acknowledged and then marks it
    failed; nothing answered the backup run, which stayed queued until the
    12-hour sweep -- holding back every other job for the policy (Prepare
    storage was disabled and the configure was never re-sent; production,
    ubiquiti, 2026-10-25, its connection dropping every few minutes).  Failed
    now, the next tick sends a fresh one."""
    pending = (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.status.in_(jobs.PENDING),
            models.BackupRun.command_id.isnot(None),
        )
        .all()
    )
    if not pending:
        return 0
    given_up = {
        row.message_id
        for row in db.query(models.MessageQueue.message_id)
        .filter(
            models.MessageQueue.message_id.in_([run.command_id for run in pending]),
            models.MessageQueue.status.in_(UNDELIVERED),
        )
        .all()
    }
    closed = 0
    for run in pending:
        if run.command_id not in given_up:
            continue
        run.status = "failed"
        run.finished_at = now
        run.message = "the host never acknowledged this command; it is sent again"
        logger.error(
            "Backup %s run %s for policy %s on host %s: the queue gave up "
            "delivering command %s; marked failed so it is sent again",
            run.action, run.id, run.policy_id, run.host_id, run.command_id,
        )  # fmt: skip
        closed += 1
    return closed


def in_window(policy: models.BackupPolicy, now: datetime) -> bool:
    if policy.window_start_hour is None:
        return True
    return (now.hour - policy.window_start_hour) % 24 < WINDOW_HOURS


def spread(policy: models.BackupPolicy) -> timedelta:
    """This host's fixed slice of the first hour (at most a quarter interval)."""
    span = min(timedelta(hours=1), timedelta(hours=policy.interval_hours) / 4)
    return span * host_offset(policy.host_id)


def capture_due_at(db: Session, policy: models.BackupPolicy) -> Optional[datetime]:
    """When the next capture may start; None = as soon as possible."""
    last = jobs.latest_run(db, policy.id, "capture", statuses=jobs.FINAL)
    if last is None:
        return None
    ended = last.finished_at or last.queued_at
    if last.status in jobs.RETRY_SOON:
        return ended + BUSY_RETRY
    if last.status not in jobs.GOOD_CAPTURE:
        return ended + FAILED_RETRY
    good = jobs.latest_run(db, policy.id, "capture", statuses=jobs.GOOD_CAPTURE)
    if policy.window_start_hour is None or policy.interval_hours < WINDOW_HOURS:
        base = good.finished_at or good.queued_at
        return base + timedelta(hours=policy.interval_hours) + spread(policy)
    # With a window, the next one starts when a window OPENS: timed from
    # when the last one finished, each start came later by the backup's
    # length, until a "while I sleep" window began running into the working
    # day (Bryan, 2026-11-02).  So it is timed from the window the last one
    # belonged to (the latest start hour at or before it): a day's interval
    # is once per window, always near its start, even after a backup that
    # ran late or by hand; two days, every other window.
    started = good.started_at or good.queued_at
    opened = started.replace(
        hour=policy.window_start_hour, minute=0, second=0, microsecond=0
    )
    if opened > started:
        opened -= timedelta(days=1)
    return opened + timedelta(hours=policy.interval_hours) + spread(policy)


def running_captures(db: Session, target_id) -> int:
    """Captures, and iCloud downloads (24.12), holding the target's slots."""
    captures = (
        db.query(models.BackupRun)
        .join(models.BackupPolicy, models.BackupPolicy.id == models.BackupRun.policy_id)
        .filter(
            models.BackupPolicy.target_id == target_id,
            models.BackupRun.action == "capture",
            models.BackupRun.status.in_(jobs.PENDING),
        )
        .count()
    )
    return captures + cloud_jobs.running_transfers(db, target_id)


def _configure(db, policy, target, host, storage_ready: bool) -> bool:
    """Send outdated job files.  True when the HOST's are current."""
    if jobs.is_self(policy, target):
        # The storage host's own backup (24.13): ONE configure for both sides.
        if policy.host_acked_version < policy.config_version and not jobs.pending(
            db, policy.id, jobs.CONFIGURE, host.id
        ):
            jobs.queue_configure(db, policy, target, host, jobs.SELF_ROLE)
        return policy.host_acked_version >= 1
    if (
        policy.host_acked_version < policy.config_version
        and not jobs.pending(db, policy.id, jobs.CONFIGURE, host.id)
        and not jobs.awaiting_prepare(db, policy)
    ):
        jobs.queue_configure(db, policy, target, host, "host")
    if (
        storage_ready
        and policy.storage_acked_version < policy.config_version
        and not jobs.pending(db, policy.id, jobs.CONFIGURE, target.storage_host_id)
    ):
        jobs.queue_configure(db, policy, target, host, "storage")
    return policy.host_acked_version >= 1


def _verifying(db, policy) -> bool:
    """A full-read verification is reading this repository.  Nothing that
    writes or removes packs runs alongside it: a prune can take the very
    snapshot being read, and a capture's session competes with it for hours
    (production 2026-12-07..11: x13s and macbookair verifications ran for
    days while captures and prunes ran on the same repository)."""
    return jobs.pending(db, policy.id, verify.VERIFY)


def _maybe_capture(db, policy, target, host, now: datetime) -> bool:
    if jobs.pending(db, policy.id, "capture") or not in_window(policy, now):
        return False
    if _verifying(db, policy):
        logger.info("Backup capture for host %s waits: a verification is reading "
                    "its repository", host.id)  # fmt: skip
        return False
    due = capture_due_at(db, policy)
    if due is not None and due > now:
        return False
    # The operator's pool (27.4): over quota past the grace period, new
    # captures stop (announced by backup_quota.meter); encrypted first.
    if quota.captures_blocked(db, policy, now):
        logger.info("Backup capture for host %s held: over quota", host.id)
        return False
    if quota.encrypt_first(db, policy, host):
        return False  # the new, encrypted repository's job files go first
    held = job_files.capture_hold(db, policy, target)
    if held is not None:  # never with older job files, nor before its repository
        logger.info("Backup capture for host %s waits: %s", host.id, held)
        return False
    if running_captures(db, target.id) >= max(1, target.max_concurrent or 1):
        logger.info("Backup capture for host %s waits: target is at capacity", host.id)
        return False
    decision = first_fit.first_capture_decision(db, policy, target, now)
    if decision == first_fit.RUN_ESTIMATE:
        # A first backup: learn whether it fits before writing anything.
        jobs.queue_run(db, policy, host.id, first_fit.ESTIMATE)
        return True
    if decision == first_fit.HOLD:
        return False
    jobs.queue_run(db, policy, host.id, "capture")
    return True


def _last_finished(db, policy, action, statuses=None) -> Optional[datetime]:
    run = jobs.latest_run(db, policy.id, action, statuses=statuses)
    return (run.finished_at or run.queued_at) if run else None


def _storage_retry_ok(db, policy, action, now: datetime) -> bool:
    """Not pending, and not a ``busy``/failed one moments ago."""
    if jobs.pending(db, policy.id, action):
        return False
    last = jobs.latest_run(db, policy.id, action)
    if last is None or last.status in ("ok", "different", "incomplete"):
        return True
    ended = last.finished_at or last.queued_at
    wait = BUSY_RETRY if last.status in jobs.RETRY_SOON else FAILED_RETRY
    return ended + wait <= now


def _protect_again(db, policy, now: datetime) -> bool:
    """The newest protect ended without protecting everything, the last
    PROTECT_TRIES protects were not all such, and PROTECT_RETRY has passed."""
    if not policy.storage_protects:
        return False
    runs = (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.policy_id == policy.id,
            models.BackupRun.action == "protect",
        )
        .order_by(models.BackupRun.queued_at.desc())
        .limit(PROTECT_TRIES)
        .all()
    )
    if not runs or runs[0].status == "ok" or runs[0].status in jobs.PENDING:
        return False
    if len(runs) == PROTECT_TRIES and all(r.status != "ok" for r in runs):
        return False
    return (runs[0].finished_at or runs[0].queued_at) + PROTECT_RETRY <= now


def _upkeep_action(db, policy, target, now: datetime) -> Optional[str]:
    """The one storage-side job this policy needs now, if any."""
    if _protect_again(db, policy, now):
        return "protect"
    captured = _last_finished(db, policy, "capture", jobs.GOOD_CAPTURE)
    pruned = _last_finished(db, policy, "prune", ("ok",))
    if captured and (pruned is None or pruned < captured):
        sealing = (target.seal_mode or "none") != "none"
        sealed = _last_finished(db, policy, "seal", ("ok",))
        if sealing and (sealed is None or sealed < captured):
            return "seal"
        return "prune"
    if captured is None:
        return None
    if _prune_without_capture(db, policy, pruned, now):
        return "prune"
    checked = _last_finished(db, policy, "check", ("ok", "different"))
    if checked is None or checked + timedelta(days=policy.check_interval_days) <= now:
        return "check"
    return None


def _prune_without_capture(db, policy, pruned, now: datetime) -> bool:
    """A prune no capture will bring (27.4 lab, 2026-12-04: a tenant over its
    quota lowered Snapshots to keep and nothing ran for 11 minutes, since a
    prune followed only a capture and a blocked tenant cannot capture):
    after new keep rules reach the storage host, and while captures are
    blocked, once every interval -- so usage can fall and the block lift on
    its own."""
    if job_files.retention_changed(db, policy):
        return True
    if not quota.captures_blocked(db, policy, now):
        return False
    every = timedelta(hours=policy.interval_hours or 24)
    return pruned is None or pruned + every <= now


def _storage_upkeep(db, policy, target, now: datetime) -> Optional[str]:
    if policy.storage_acked_version < 1:
        return None
    action = _upkeep_action(db, policy, target, now)
    if action is None or not _storage_retry_ok(db, policy, action, now):
        return None
    if any(jobs.pending(db, policy.id, a) for a in jobs.STORAGE_ACTIONS):
        return None  # one storage job per repository at a time
    if _verifying(db, policy):
        return None  # never under a verification's read
    # A protect again is outside the capture chain: seal and prune followed
    # the first one already.
    record = {"chain": False} if action == "protect" else None
    jobs.queue_run(db, policy, target.storage_host_id, action, record=record)
    return action


def _eligible(host: Optional[models.Host]) -> bool:
    return (
        host is not None
        and host.approval_status == "approved"
        and bool(host.active)
        and jobs.equipped(host)[0]
    )


def _target_policies(db: Session, target) -> List[models.BackupPolicy]:
    return (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.target_id == target.id)
        .all()
    )


def _policy_host(db: Session, policy) -> Optional[models.Host]:
    return db.query(models.Host).filter(models.Host.id == policy.host_id).first()


def _requested(db: Session, target) -> List[models.BackupPolicy]:
    return (
        db.query(models.BackupPolicy)
        .filter(
            models.BackupPolicy.target_id == target.id,
            models.BackupPolicy.capture_requested_at.isnot(None),
        )
        .order_by(models.BackupPolicy.capture_requested_at)
        .all()
    )


def start_requested(db: Session, actor: str = jobs.SYSTEM_ACTOR) -> int:
    """Start requested captures (a bulk "Back up now") oldest first, while
    the target has a free slot.  The rest keep waiting: each finished
    capture calls this again, and so does every tick.  A request a host can
    no longer run is dropped, loudly."""
    db.flush()
    return sum(_start_requested_on(db, target, actor) for target in jobs.targets(db))


def _start_requested_on(db: Session, target, actor: str) -> int:
    """start_requested for one target: each has its own concurrency."""
    if backup_proxy.held(target):
        return 0  # the requests wait: proxy not set up yet, or still on NFS
    free = max(1, target.max_concurrent or 1) - running_captures(db, target.id)
    started = 0
    for policy in _requested(db, target):
        host = _policy_host(db, policy)
        if not _eligible(host) or policy.host_acked_version < 1:
            logger.warning(
                "Backup now for policy %s dropped: host %s can no longer run it",
                policy.id,
                policy.host_id,
            )
            policy.capture_requested_at = None
            continue
        if jobs.pending(db, policy.id, "capture"):
            policy.capture_requested_at = None  # already running: satisfied
            continue
        if quota.captures_blocked(db, policy):
            logger.error("Backup now for policy %s dropped: over quota", policy.id)
            policy.capture_requested_at = None
            continue
        if started >= free:
            break
        if quota.encrypt_first(db, policy, host) or job_files.capture_hold(
            db, policy, target
        ):
            # A pool host's first backup is encrypted first (27.4), and no
            # capture runs before the host has the CURRENT job files and its
            # repository is ready: the request stays and starts once they
            # have gone out (a later pass), never in the clear.
            continue
        jobs.queue_run(db, policy, host.id, "capture", actor)
        policy.capture_requested_at = None
        started += 1
    return started


def configure_now(db: Session) -> None:
    """Send outdated job files at once rather than on the next tick: a saved
    target or policy takes effect while the operator is watching.  Queues
    configuration only -- never a capture."""
    db.flush()
    for target in jobs.targets(db):
        if backup_proxy.held(target):
            continue  # restate-proxy not set up yet, or still on NFS: nothing
        storage_ready = _eligible(jobs.storage_host(db, target))
        for policy in _target_policies(db, target):
            host = _policy_host(db, policy)
            if _eligible(host):
                _configure(db, policy, target, host, storage_ready)
    backup_replicas.configure_pending(db)  # off-site copies' job files (27.3)


def reconcile(db: Session, now: Optional[datetime] = None) -> int:
    """One database's pass; how many jobs were queued.

    Every policy is configured, enabled or not: a host backed up only by
    "Back up now" still needs its job files.  ``enabled`` governs only the
    scheduled captures.  Storage upkeep (seal, prune, check) follows any
    capture, scheduled or manual.
    """
    now = now or jobs.now()
    # Multi-tenancy (27.4): this tenant's backup keys into its own OpenBAO
    # mount, a few a pass (commits before deleting an old copy).
    tenant_key_vault.migrate(db)
    # Four-eyes requests no one decided: expired, and what they kept in
    # OpenBAO removed (28.5), even when no one opens the approvals card.
    from backend.services import backup_four_eyes  # noqa: PLC0415

    backup_four_eyes.expire_due(db, now)
    from backend.services import fleet_rate_hold  # noqa: PLC0415

    fleet_rate_hold.prune(db, now)  # the rate-based hold's old ledger rows
    fail_stuck(db, now)
    fail_undeliverable(db, now)
    removed = jobs.prune_run_history(db, now)
    if removed:
        logger.info("Backup job history: removed %d runs older than %d days",
                    removed, jobs.RUN_RETENTION_DAYS)  # fmt: skip
    default = jobs.default_target(db)
    if default is None:
        return 0
    # The operator's pool (27.4): this tenant's usage against its quota.
    quota.meter(db, now, get_active_tenant())
    # Tag policies first (Pro+ 24.6): a host tagged since the last pass gets
    # its policy, and its job files, on this same pass.
    tag_policies.resolve(db)
    queued = start_requested(db)  # asked for first, then the schedule
    for target in jobs.targets(db):  # several are Enterprise (27.3)
        queued += _reconcile_target(db, target, now)
    # iCloud Photos to local (24.12), on the default target's storage host:
    # never raises.
    queued += cloud_tick.reconcile(db, default, now)
    # Off-site copies (27.3): job files, and copies that stalled.
    backup_replicas.tick(db, now)
    backup_moves.tick(db, now)  # moves with their backups: check, switch
    # Backups of hosts that are gone (28.24): the notice, stalled removals.
    from backend.services import backup_gone_notice  # noqa: PLC0415

    backup_gone_notice.tick(db, now)
    # The off-site cloud copy (27.3, Pro+): each copy's upload at its hour.
    # Without the engine nothing starts (the copy is frozen, never removed).
    from backend.services import backup_offsite_runs  # noqa: PLC0415

    backup_offsite_runs.tick(db, now)
    # Fleet restore jobs (27.2, Enterprise): finished hosts, the next wave.
    from backend.services import backup_fleet_restore  # noqa: PLC0415

    backup_fleet_restore.tick(db, now)
    # Recoveries (27.2): restores elsewhere, clones, rebuilds and drills.
    from backend.services import backup_recovery_hooks  # noqa: PLC0415

    backup_recovery_hooks.tick(db, now)
    return queued + reach_checks(db, now)


def _reconcile_target(db: Session, target, now: datetime) -> int:
    """One target's share of a pass: its keys, grants and policies.  A
    target on restate-proxy with no proxy address yet gets nothing: its
    hosts are sent no job files and no jobs (and never NFS ones instead)
    until the tenant chooses the storage host that runs restate-proxy; the
    Backups page shows it as not set up yet.  A target still on NFS (28.10)
    gets nothing either, until it is switched to restate-proxy."""
    if backup_proxy.nfs_retired(target):
        _warn_nfs_target(target)
        return 0
    if backup_proxy.proxy_pending(target):
        logger.debug("Backup target %s: restate-proxy not set up yet; "
                     "nothing sent", target.id)  # fmt: skip
        return 0
    # Keys first, so a rotated key's job files go out on this same pass --
    # and the signer's post-quantum half once its storage host can use it.
    rotate_keys(db, target, now)
    backup_signing.add_pq_signer(db, target)
    # restate-proxy (25.5): a host joined, left or was deleted -- re-send the
    # storage host's grants on this same pass.
    backup_proxy.sync_clients(db, target)
    storage_ready = _eligible(jobs.storage_host(db, target))
    queued = 0
    for policy in _target_policies(db, target):
        host = _policy_host(db, policy)
        if not _eligible(host):
            continue
        if not _configure(db, policy, target, host, storage_ready):
            continue
        if policy.enabled and not reach.blocked(db, host):
            queued += int(_maybe_capture(db, policy, target, host, now))
        if storage_ready and _storage_upkeep(db, policy, target, now):
            queued += 1
        queued += int(verify.maybe_verify(db, policy, host, now))
        queued += int(backup_rekey.tick(db, policy))  # 28.18
    return queued


# Targets still on NFS already warned about by this process: once per
# target per startup, not on every tick.
_NFS_WARNED: set = set()


def _warn_nfs_target(target) -> None:
    key = (get_active_tenant(), str(target.id))
    if key in _NFS_WARNED:
        return
    _NFS_WARNED.add(key)
    logger.warning(
        "Backup target %s (%s) is still on NFS, which SysManage no longer "
        "supports: no job files or jobs are sent for its hosts until it is "
        "switched to restate-proxy", target.id, target.name,
    )  # fmt: skip


def reach_checks(db: Session, now: datetime) -> int:
    """Ask hosts whose agents can check whether they reach the backup storage
    (services/backup_reach.py), where one is due; how many were asked."""
    asked = 0
    hosts = (
        db.query(models.Host)
        .filter(models.Host.approval_status == "approved", models.Host.active)
        .all()
    )
    for host in hosts:
        if asked >= REACH_CHECKS_PER_TICK:
            break
        if reach.can_check(host) and reach.due(db, host, now):
            asked += int(reach.start(db, host) is not None)
    return asked


def _encryption_engine():
    """backup_engine when it is loaded and backup encryption is licensed."""
    # pylint: disable=import-outside-toplevel
    from backend.licensing.module_loader import module_loader  # noqa: PLC0415

    engine = module_loader.get_module("backup_engine")
    if engine is None or not hasattr(engine, "rotate_due"):
        return None
    try:
        from backend.licensing.features import FeatureCode  # noqa: PLC0415
        from backend.licensing.license_service import (  # noqa: PLC0415
            license_service,
        )

        if not license_service.has_feature(FeatureCode.BACKUP_ENCRYPTION):
            return None
    except Exception:  # pylint: disable=broad-except
        logger.debug("license check failed; no key rotation", exc_info=True)
        return None
    return engine


def rotate_keys(db: Session, target, now: datetime) -> int:
    """Pro+ backup_engine (24.6 S5): rotate the encryption keys that are due
    (every ``key_rotation_days`` of the target, default 365).  The engine
    logs and retries its own failures; anything else is logged here and
    never stops the backups this tick queued."""
    engine = _encryption_engine()
    if engine is None:
        return 0
    # A key SysManage never holds (25.9 escrow, 28.5 tenant) is its owner's.
    policies = [
        p
        for p in _target_policies(db, target)
        if p.encrypt_public_key and not jobs.escrow_keyed(p)
    ]
    if not policies:
        return 0
    try:
        rotated = engine.rotate_due(db, target, policies, now=now, logger=logger)
    except Exception:  # pylint: disable=broad-except
        logger.exception("Backup key rotation failed for target %s", target.id)
        return 0
    # New keys an existing break-glass export lacks: tell the backup
    # managers (when e-mail is configured), 2026-11-03.
    backup_escrow.remind_after_rotation(db, rotated or 0)
    return rotated


def run_one_tick() -> int:
    """One pass over every host database.  Never raises."""
    queued = 0
    for label, tenant_id, db in iter_host_databases():
        try:
            # The tenant, as a request would have it: what the pass does for
            # Pro+ -- a key rotated on schedule -- lands in that tenant's
            # OpenBAO path, never the server's (lab, 2026-11-02).
            with tenant_scope(tenant_id):
                queued += reconcile(db)
            db.commit()
        except Exception:  # pylint: disable=broad-except
            logger.exception("Backup scheduling failed for %s", label)
            db.rollback()
        finally:
            db.close()
    return queued


async def backup_tick_service() -> None:
    await run_periodic(
        "Backup tick",
        run_one_tick,
        TICK_INTERVAL_SECONDS,
        ERROR_BACKOFF_SECONDS,
        logger=logger,
    )


def start_if_licensed():
    """Community: always starts.  The task, or None when it cannot."""
    global _TASK  # pylint: disable=global-statement
    if _TASK is not None and not _TASK.done():
        return _TASK
    try:
        _TASK = singleton_task(backup_tick_service())
        logger.info("Backup scheduler tick started")
        return _TASK
    except Exception as exc:  # pylint: disable=broad-except
        logger.warning("Backup tick did not start: %s", exc)
        return None
