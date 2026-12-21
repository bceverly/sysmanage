# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What the Backups page shows (ROADMAP Phase 24): serialized rows, each
host's backup status and coverage, and the target's warnings.

Status, worst first: ``not_equipped`` (the agent cannot run restate, with
its reason), ``running`` (a capture is in progress -- it outranks how the
previous one ended, which is still in ``last_capture``), ``waiting_window``
(a capture a closed maintenance window holds; an overdue or failed host
stays overdue or failed, with ``capture_held``), ``failed`` (the
last capture failed or was untrusted),
``overdue`` (no good capture for twice the interval), ``incomplete`` (the
last capture skipped unreadable files), ``never``, ``ok``; and ``disabled``
or ``no_policy``.  A keyless ``check`` is ``metadata_only``: it proves the
repository's structure, not its content, and is never shown as "verified".
"""

import json
from datetime import timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session, object_session

from backend.persistence import models
from backend.services import backup_equip
from backend.services import backup_key_kinds
from backend.services import backup_reach
from backend.services import backup_run_index
from backend.services import backup_server
from backend.services import backup_server_paths as server_paths
from backend.services import backup_tag_policies
from backend.services import backup_first_fit as first_fit
from backend.services import backup_forecast
from backend.services import backup_jobs as jobs
from backend.services import backup_moves
from backend.services import backup_offsite_coverage as offsite_coverage
from backend.services import backup_package_restore as package_restore
from backend.services import backup_proxy
from backend.services import backup_replicas
from backend.services import backup_proxy_limits
from backend.services import backup_quota
from backend.services import backup_storage_audit as storage_audit
from backend.services import backup_storage_health as storage_health
from backend.services import backup_storage_status as storage_status
from backend.services import backup_verify
from backend.services import backup_tick
from backend.services import queue_clock

OVERDUE_GRACE = timedelta(hours=1)
# A target on restate-proxy with no proxy address yet (27.4 pool targets):
# shown for attention, never counted as a broken storage side.
PROXY_NOT_SET_UP = "proxy_not_set_up"
# A target still on NFS (28.10): a problem -- nothing is sent to its hosts
# until it is switched to restate-proxy.
NFS_RETIRED = "nfs_retired"
# Before restate said which package managers a restore reinstalls (and for a
# host whose restate has not been asked yet): Debian and Ubuntu, whose apt it
# reinstalls.  Windows unless its agent can run backups (an older agent
# cannot drive restate there).
FULL_COVERAGE = ("ubuntu", "debian")
UNSUPPORTED = ("windows",)


def iso(value) -> Optional[str]:
    return value.isoformat() if value else None


def _json(text: Optional[str]) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _name(db: Session, target_id: Any) -> Optional[str]:
    found = db.get(models.BackupTarget, target_id) if target_id else None
    return found.name if found else None


def _copies_from(db: Session, target: models.BackupTarget) -> List[str]:
    """The targets that copy off-site into ``target``, by name."""
    return sorted(
        other.name
        for other in jobs.targets(db)
        if str(other.replica_target_id or "") == str(target.id)
    )


def _offsite_seal(db: Session, target: models.BackupTarget) -> Optional[Dict[str, Any]]:
    """Whether this target's off-site copy is immutable (27.3): the source
    can only append to it (always: its token's grant is ``append``), and
    whether the off-site target also seals it, for how long.  None without
    an off-site copy."""
    holder = (
        db.get(models.BackupTarget, target.replica_target_id)
        if target.replica_target_id
        else None
    )
    if holder is None:
        return None
    mode = holder.seal_mode or "none"
    return {
        "append_only": True,
        "sealed": mode != "none",
        "mode": mode,
        "keep_days": holder.seal_keep_days if mode != "none" else None,
    }


def _backs_up(host: models.Host) -> bool:
    """This host's agent can run backups here (it advertises the capability,
    and a proxy-only host's target is on the proxy)."""
    return jobs.equipped(host)[0]


def coverage(host: models.Host, policy: Optional[models.BackupPolicy] = None) -> str:
    """``full`` (files, and a restore reinstalls the packages),
    ``files_and_list`` (files, and the package list for a person to
    reinstall from), or ``unsupported`` (restate has no driver there).

    From what the host's own restate reports when it has (``reinstall`` /
    ``package_list``, restate 3.5.0.4); otherwise from the OS's name.  macOS
    was "unsupported" here long after its backups worked (2026-11-30)."""
    found = set(jobs.abilities(policy)) if policy is not None else set()
    if "reinstall" in found:
        return "full"
    if "package_list" in found:
        return "files_and_list"
    platform = (host.platform or "").lower()
    if platform in UNSUPPORTED and not found and not _backs_up(host):
        return "unsupported"
    release = (host.platform_release or "").lower()
    if release.startswith(FULL_COVERAGE):
        return "full"
    return "files_and_list"


def _lead_warnings(db: Session, target: models.BackupTarget) -> List[str]:
    """The warnings shown ahead of a target's storage warnings, in order."""
    warnings = backup_quota.warnings(db, target)
    if backup_proxy.proxy_pending(target):
        # Not a failure: nothing is sent to its hosts until it is set up.
        warnings = [PROXY_NOT_SET_UP] + warnings
    if backup_proxy.nfs_retired(target):
        warnings = [NFS_RETIRED] + warnings
    return warnings


def _signing(target: models.BackupTarget) -> Optional[Dict[str, Any]]:
    """The snapshot signer's fingerprint and since when, or None."""
    if target.sign_fingerprint and target.sign_public_key:
        return {
            "fingerprint": target.sign_fingerprint,
            "since": iso(target.signing_enabled_at),
        }
    return None


def target_dict(target: models.BackupTarget, db: Session) -> Dict[str, Any]:
    storage = jobs.storage_host(db, target)
    ready, reason = jobs.equipped(storage) if storage else (False, "no_storage_host")
    status = storage_status.storage_status(db, target) if ready else None
    health = storage_health.storage_health(db, target, storage)
    warnings = storage_status.target_warnings(target, storage, ready, status, health)
    audit = storage_audit.summarize(db, target)
    warnings += storage_audit.warnings(audit)
    # Data on the storage host backed up nowhere else (2026-12-20).
    coverage = offsite_coverage.target_warnings(db, target, storage)
    warnings += coverage
    quota = backup_quota.view(db, target)  # the operator's pool (27.4)
    warnings = _lead_warnings(db, target) + warnings
    return {
        "id": str(target.id),
        "name": target.name,
        # 27.3: where it is, whether new hosts go to it, and how many use it.
        "location": target.location,
        "is_default": bool(target.is_default),
        "hosts": db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.target_id == target.id)
        .count(),
        "host_mount_point": target.host_mount_point,
        "storage_host_id": (
            str(target.storage_host_id) if target.storage_host_id else None
        ),
        "storage_hostname": storage.fqdn if storage else None,
        # As the storage host's agent last reported (2026-12-04).
        "storage_restate_proxy_version": (
            getattr(storage, "restate_proxy_version", None) if storage else None
        ),
        "storage_path": target.storage_path,
        "storage_reason": None if ready else reason,
        "max_concurrent": target.max_concurrent,
        "max_concurrent_verify": target.max_concurrent_verify or 1,
        "seal_mode": target.seal_mode or "none",
        "zfs_dataset": target.zfs_dataset,
        "btrfs_snapshot_dir": target.btrfs_snapshot_dir,
        "seal_keep_days": jobs.seal_keep_days(target),
        "cache_budget_gb": jobs.cache_budget_gb(target),
        "space_low_percent": storage_health.space_thresholds(target)[0],
        "space_critical_percent": storage_health.space_thresholds(target)[1],
        "storage_fs": {
            "type": target.storage_fs_type,
            "mount_point": target.storage_fs_mount,
            "btrfs_subvolume": target.storage_is_btrfs_subvolume,
            "checked_at": iso(target.storage_fs_checked_at),
        },
        "storage_status": status,
        "storage_health": health,
        # Pro+ capacity forecasting (growth per day, days to the marks).
        "forecast": backup_forecast.for_target(db, target, health, jobs.now()),
        "storage_audit": audit,
        "service_account": target.service_account or jobs.DEFAULT_SERVICE_ACCOUNT,
        # How hosts reach the storage: restate-proxy (25.5); ``nfs`` with
        # ``retired`` for a target left on NFS (28.10).
        "transport": backup_proxy.target_view(target),
        # Off-site copies (27.3): where this target copies to, and whether
        # another copies into it.
        "replica_target_id": (
            str(target.replica_target_id) if target.replica_target_id else None
        ),
        "replica_target": _name(db, target.replica_target_id),
        "copies_from": _copies_from(db, target),
        # Is that copy immutable: append-only for this site, and sealed there?
        "offsite_seal": _offsite_seal(db, target),
        # Bandwidth by the hour through the proxy (Pro+, 25.7).
        "proxy_bandwidth": backup_proxy_limits.view(
            target, jobs.target_storage_abilities(db, target.id)
        ),
        # Snapshot signing (Pro+ 24.6): the signer's fingerprint, or None.
        "signing": _signing(target),
        # Multi-tenancy (27.4): the operator's pool this target is on, and
        # the tenant's quota there; None for the tenant's own storage.
        "pool_id": str(target.pool_id) if getattr(target, "pool_id", None) else None,
        "quota": quota,
        "offsite_coverage": (
            offsite_coverage.target_detail(db, target, storage) if coverage else None
        ),
        "warnings": warnings,
        "problem": storage_status.has_problem(warnings)
        or NFS_RETIRED in warnings
        or storage_audit.has_error(audit)
        or "quota_blocked" in warnings,
        "created_at": iso(target.created_at),
        "updated_at": iso(target.updated_at),
    }


def _running_version(policy: models.BackupPolicy) -> Optional[str]:
    """The restate a run going on now on the host uses, when its agent said:
    the policy's version is the last FINISHED run's, so a capture under a
    newly installed restate showed the old one (x13s, 2026-12-03)."""
    db = object_session(policy)
    if db is None:
        return None
    row = (
        db.query(models.BackupRun.restate_version)
        .filter(
            models.BackupRun.policy_id == policy.id,
            models.BackupRun.host_id == policy.host_id,
            models.BackupRun.status == jobs.RUNNING,
            models.BackupRun.restate_version.isnot(None),
        )
        .order_by(models.BackupRun.started_at.desc())
        .first()
    )
    return row[0] if row else None


def policy_dict(policy: models.BackupPolicy) -> Dict[str, Any]:
    return {
        "id": str(policy.id),
        "host_id": str(policy.host_id),
        "target_id": str(policy.target_id),
        "enabled": bool(policy.enabled),
        "interval_hours": policy.interval_hours,
        "window_start_hour": policy.window_start_hour,
        "keep_last": policy.keep_last,
        "keep_daily": policy.keep_daily or 0,
        "keep_weekly": policy.keep_weekly or 0,
        "keep_monthly": policy.keep_monthly or 0,
        "keep_yearly": policy.keep_yearly or 0,
        # Pro+ scheduled verification: a full-read check every N days (0 = off).
        "verify_interval_days": policy.verify_interval_days or 0,
        # The storage host's restate honors a yearly count (2.2.0.12+).
        "yearly_supported": "keep_yearly" in jobs.storage_abilities(policy),
        "check_interval_days": policy.check_interval_days,
        "quiesce": server_paths.quiesce(policy),
        "quiesce_with": jobs.quiesce_names(policy),
        # The SysManage server's own backup (25.9).
        "server_preset": server_paths.server_policy(policy),
        "abilities": jobs.abilities(policy),
        # None: not reported yet (older agent or restate) -- names are typed.
        "available_hooks": (
            json.loads(policy.available_hooks) if policy.available_hooks else None
        ),
        # The network shares the host's backup leaves out (None: not reported).
        "network_mounts": _json(getattr(policy, "network_mounts", None)),
        "keep_paths": jobs.path_rules(policy).get("keep_paths", []),
        "skip_paths": jobs.path_rules(policy).get("skip_paths", []),
        "estimate_bytes": policy.estimate_bytes,
        "repository_bytes": policy.repository_bytes,
        "config_version": policy.config_version,
        "configured": policy.host_acked_version >= policy.config_version,
        "storage_configured": policy.storage_acked_version >= policy.config_version,
        # Prepare storage needs only job files the storage host has confirmed
        # once (backups._run_host), not the latest: a change held by a
        # maintenance window must not block it.
        "storage_ready": policy.storage_acked_version >= 1,
        # The storage host has not given this repository its own export yet.
        "needs_prepare": storage_audit.needs_prepare(policy),
        "restate_version": _running_version(policy) or policy.restate_version,
        "storage_restate_version": policy.storage_restate_version,
        # Pro+ backup_engine: the current repository's key (never the secret
        # key) and the plain repository it replaced, still restorable.
        "encryption": (
            {
                "fingerprint": policy.encrypt_fingerprint,
                # post-quantum (ML-KEM-1024 + X448) or openpgp: new captures' key.
                "key_kind": backup_key_kinds.key_kind(policy.encrypt_public_key),
                "since": iso(policy.encrypted_at),
                "previous_repository": policy.previous_repository_dir,
            }
            if jobs.encrypted(policy)
            else None
        ),
    }


def check_label(run: models.BackupRun) -> Optional[str]:
    """``verified`` only for a full read; a keyless check is metadata-only."""
    if run.action != "check" or run.status not in ("ok", "different"):
        return None
    result = _json(run.result) or {}
    if result.get("metadata_only") or not result.get("read_all"):
        return "metadata_check_passed" if run.status == "ok" else "metadata_changed"
    return "verified" if run.status == "ok" else "changed"


def run_dict(run: models.BackupRun) -> Dict[str, Any]:
    result = _json(run.result)
    return {
        "id": str(run.id),
        "policy_id": str(run.policy_id),
        "host_id": str(run.host_id),
        "action": run.action,
        "status": run.status,
        "exit_code": run.exit_code,
        "queued_at": iso(run.queued_at),
        "started_at": iso(run.started_at),
        "finished_at": iso(run.finished_at),
        "snapshot": run.snapshot,
        "message": run.message,
        "restate_version": run.restate_version,
        "requested_by": run.requested_by,
        "progress": _json(run.progress),
        "result": result,
        "check_label": check_label(run),
        "parameters": _json(run.parameters),
        # What a package restore's script will do (Pro+ 24.6), for the dialog.
        "package_summary": (
            package_restore.summary(result) if run.action == jobs.RESTORE else None
        ),
    }


def snapshot_dict(row: models.BackupSnapshot) -> Dict[str, Any]:
    return {
        "id": str(row.id),
        "name": row.name,
        "created_at": iso(row.created_at),
        "bytes": row.bytes,
        "new_bytes": row.new_bytes,
        "unique_bytes": row.unique_bytes,
        "files": row.files,
        "signed": bool(row.signed),
        "signer": row.signer,
        "seen_at": iso(row.seen_at),
        "gone_at": iso(row.gone_at),
    }


def _status(db: Session, policy, last_capture, now) -> str:
    good = jobs.latest_run(db, policy.id, "capture", statuses=jobs.GOOD_CAPTURE)
    if last_capture is None:
        return "never"
    if last_capture.status in ("failed", "untrusted"):
        return "failed"
    if good is not None:
        ended = good.finished_at or good.queued_at
        if ended + timedelta(hours=2 * policy.interval_hours) + OVERDUE_GRACE < now:
            return "overdue"
        if last_capture.status == "incomplete":
            return "incomplete"
        return "ok"
    return "overdue" if last_capture.status in jobs.RETRY_SOON else "never"


def _running(db: Session, policy: models.BackupPolicy):
    """The policy's newest queued or running job, if any."""
    return (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.policy_id == policy.id,
            models.BackupRun.status.in_(jobs.PENDING),
        )
        .order_by(models.BackupRun.queued_at.desc())
        .first()
    )


def _recent_runs(db: Session, policy, last_capture, running) -> Dict[str, Any]:
    """The last capture, last good capture, last check and running job."""
    good = jobs.latest_run(db, policy.id, "capture", statuses=jobs.GOOD_CAPTURE)
    last_check = jobs.latest_run(db, policy.id, "check", statuses=jobs.FINAL)
    found = {
        "last_capture": last_capture,
        "last_good_capture": good,
        "last_check": last_check,
        "running": running,
    }
    return {key: run_dict(run) if run else None for key, run in found.items()}


def host_status(
    db: Session, host: models.Host, now=None, server_id: Any = False
) -> Dict[str, Any]:
    """One host's backup summary, for the hosts table and the Info tab.
    ``server_id``: the server's own host, when the caller found it already
    (the hosts table, once for every row)."""
    now = now or jobs.now()
    if server_id is False:
        server_id = backup_server.server_host_id(db)
    server_host = server_id is not None and str(host.id) == str(server_id)
    ready, reason = jobs.equipped(host)
    if ready and jobs.nfs_held(db, host):
        # Its target is still on NFS (28.10): it is sent nothing.
        ready, reason = False, backup_proxy.NFS_RETIRED
    policy = (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.host_id == host.id)
        .first()
    )
    entry: Dict[str, Any] = {
        "host_id": str(host.id),
        "fqdn": host.fqdn,
        "platform": host.platform,
        "platform_release": host.platform_release,
        "equipped": ready,
        "reason": reason,
        # Equip for backup: the latest attempt, and why it cannot start now
        # (None when it can) -- see services/backup_equip.py.
        "equip": backup_equip.state(db, host.id, now),
        "equip_blocker": backup_equip.blocker(db, host, now),
        # Can it reach the backup storage?  None = not known (never blocks).
        "reach": backup_reach.state(db, host),
        "coverage": coverage(host, policy),
        # What its agent last reported, with or without a policy (2026-12-04).
        "restate_version": getattr(host, "restate_version", None),
        "restate_proxy_version": getattr(host, "restate_proxy_version", None),
        "policy": policy_dict(policy) if policy else None,
        # Where its settings come from (24.6): its own, or a tag policy.
        "policy_source": backup_tag_policies.source_of(db, policy),
        # The SysManage server's own host (25.9): Configure opens the server
        # dialog, and an ordinary policy on it is flagged.
        "server_host": server_host,
        "needs_server_policy": server_host
        and backup_server.needs_server_policy(policy),
        "last_capture": None,
        "last_good_capture": None,
        "last_check": None,
        "running": None,
        "capture_requested": False,
        "capture_held": False,
        "next_due": None,
        "snapshot_count": 0,
        "first_fit": None,
        "verification": None,
    }
    if policy is None:
        entry["status"] = "no_policy" if ready else "not_equipped"
        return entry
    _policy_status(db, entry, policy, ready, now)
    # Off-site copies (27.3): where, how far behind, how big.
    entry["offsite"] = backup_replicas.view(db, policy, now)
    # Moving to another target with its backups (27.3).
    entry["move"] = backup_moves.view(db, policy, now)
    return entry


def _policy_status(
    db: Session, entry: Dict[str, Any], policy, ready: bool, now
) -> None:
    """Fill ``entry`` for a host that has a policy: its runs, schedule,
    snapshots and status."""
    last_capture = jobs.latest_run(db, policy.id, "capture", statuses=jobs.FINAL)
    running = _running(db, policy)
    entry.update(_recent_runs(db, policy, last_capture, running))
    # A bulk "Back up now" waiting for a free slot under the target's cap.
    entry["capture_requested"] = policy.capture_requested_at is not None
    due = backup_tick.capture_due_at(db, policy)
    capturing = running is not None and running.action == "capture"
    entry["next_due"] = iso(due or now) if policy.enabled and not capturing else None
    entry["snapshot_count"] = (
        db.query(models.BackupSnapshot)
        .filter(
            models.BackupSnapshot.policy_id == policy.id,
            models.BackupSnapshot.gone_at.is_(None),
        )
        .count()
    )
    entry["first_fit"] = first_fit.fit(db, policy, jobs.target_of(db, policy))
    entry["verification"] = backup_verify.state(db, policy, now)
    # A capture a closed maintenance window holds is waiting, not backing up
    # (14.2): it is sent when the window opens.
    held = capturing and _held(db, running)
    entry["capture_held"] = held
    if not ready:
        entry["status"] = "not_equipped"
    elif capturing:
        entry["status"] = _capturing_status(db, policy, last_capture, now, held)
    elif not policy.enabled:
        entry["status"] = "disabled"
    else:
        entry["status"] = _status(db, policy, last_capture, now)


def _held(db: Session, run: models.BackupRun) -> bool:
    found = queue_clock.delivery(db, run.command_id)
    return found is not None and found.held


def _capturing_status(db: Session, policy, last_capture, now, held: bool) -> str:
    """``running``, or ``waiting_window`` while a window holds the capture --
    unless the host is already overdue or failed: that still needs a look,
    and a window that never opens must not hide it."""
    if not held:
        return "running"
    underlying = _status(db, policy, last_capture, now)
    return underlying if underlying in ("overdue", "failed") else "waiting_window"


def overview(db: Session) -> Dict[str, Any]:
    every = jobs.targets(db)  # the default first (27.3)
    hosts = (
        db.query(models.Host)
        .filter(models.Host.approval_status == "approved")
        .order_by(models.Host.fqdn)
        .all()
    )
    server_id = backup_server.server_host_id(db)
    with backup_run_index.run_index(db):  # one query for every latest_run
        rows: List[Dict[str, Any]] = [
            host_status(db, host, server_id=server_id) for host in hosts
        ]
    counts: Dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    versions = sorted(
        {
            version
            for row in rows
            if row["policy"]
            for version in (
                row["policy"]["restate_version"],
                row["policy"]["storage_restate_version"],
            )
            if version
        }
    )
    shown = [dict(target_dict(t, db), is_default=i == 0) for i, t in enumerate(every)]
    return {
        # The default target, as before several (27.3), and every target.
        "target": shown[0] if shown else None,
        "targets": shown,
        "hosts": rows,
        "counts": counts,
        "restate_versions": versions,
        # The SysManage server's own backup (25.9): warned on while it has none.
        "server": backup_server.status(db, rows),
    }


# Host statuses the dashboard flags: no good backup in time, a run that
# ended incomplete (files it could not read, a service it could not pause),
# or a failed one.
ATTENTION_STATUSES = ("overdue", "incomplete", "failed")


def target_problem(data: Dict[str, Any]) -> bool:
    """A target's storage side is broken: no storage host, stale seal /
    prune / check, a failed drive or critically full storage."""
    return any(t["problem"] for t in data.get("targets") or [])


def target_problems(data: Dict[str, Any]) -> int:
    """How many targets have a broken storage side: each counts once."""
    return sum(1 for t in data.get("targets") or [] if t["problem"])


def attention_count(data: Dict[str, Any]) -> int:
    """What the dashboard flags: hosts in ATTENTION_STATUSES, plus the
    target once when its storage side is broken."""
    hosts = sum(data["counts"].get(s, 0) for s in ATTENTION_STATUSES)
    # A host whose first backup would not fit is held: it needs a look too.
    held = sum(
        1
        for row in data["hosts"]
        if row["status"] not in ATTENTION_STATUSES
        and row.get("first_fit")
        and not row["first_fit"]["fits"]
    )
    return hosts + held + target_problems(data) + int(server_unprotected(data))


def server_unprotected(data: Dict[str, Any]) -> bool:
    """The server's host is known, has no good backup, and its host row is not
    already counted (an unidentified server is warned on, not counted)."""
    server = data.get("server") or {}
    return (
        server.get("status") in ("no_policy", "no_good_backup")
        and server.get("host_status") not in ATTENTION_STATUSES
    )
