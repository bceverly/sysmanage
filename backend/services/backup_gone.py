# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backups of hosts that are gone (ROADMAP 28.24): the record.

Deleting a host cascaded its backup policy, snapshot catalog and legal holds
out of the database while its repository stayed on the storage host.  Now
the facts are kept first, in ``backup_gone_repository``: one row per
repository (the current one, and the one before encryption when it still
holds snapshots), with every snapshot, the holds, the size, the target and
the storage host.  The old rows still cascade away -- this one carries what
is needed, so no query elsewhere has to learn about hosts that are not
there.  The same happens when a host's backup policy is deleted (its
repository also stays on storage).

Keeping the record must never stop a host from being deleted:
``retain_host`` runs in a savepoint and logs whatever goes wrong.

Hosts still here but silent for longer than the threshold (an admin
setting, default 30 days) with backups on storage are found live
(``silent_hosts``); nothing is copied for them until their backups are
removed.

Every edition: detection, the notice and both removals (never hold safety
hostage); only four-eyes approval needs a license.
"""

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy.orm import Session, object_session

from backend.config import config, settings_service
from backend.persistence import models
from backend.persistence.tenant_context import get_active_tenant
from backend.services import backup_jobs as jobs
from backend.services import backup_pool_usage as pool_usage

logger = logging.getLogger(__name__)

SETTING_DAYS = "backup_gone_host_days"
SETTING_RULE = "backup_gone_safe_rule"
# Days ahead of a gone host's cloud copy expiring that the managers are told.
SETTING_EXPIRY = "backup_gone_expiry_days"
DEFAULT_DAYS = 30
DEFAULT_EXPIRY_DAYS = 30
MIN_DAYS, MAX_DAYS = 1, 3650
# Safe removal: every snapshot copied off-site (default), or the newest.
RULE_ALL, RULE_NEWEST = "all", "newest"
RULES = (RULE_ALL, RULE_NEWEST)

DELETED, POLICY, SILENT, FOUND = "deleted", "policy", "silent", "found"
KEPT, AWAITING, CONFIRMING = "kept", "awaiting_approval", "confirming"
REMOVING, REMOVED, FAILED, ABSENT = "removing", "removed", "failed", "absent"
# A row in one of these may be asked to go (again).
REMOVABLE = (KEPT, FAILED)
# Shown as still on storage.
ON_STORAGE = (KEPT, AWAITING, CONFIRMING, REMOVING, FAILED)


# --- settings -------------------------------------------------------------------


def _tenant() -> Optional[str]:
    return get_active_tenant() if config.is_multitenancy_enabled() else None


def _get(key: str, db: Optional[Session] = None) -> Any:
    """The tenant's setting, else the server's -- read through ``db`` when
    the caller has one (the scheduler pass), so no second session is
    opened in the middle of its transaction."""
    tenant_id = _tenant()
    if tenant_id:
        return settings_service.get_tenant_setting(tenant_id, key)
    if db is None:
        return settings_service.get_setting(key)
    row = db.query(models.ServerConfiguration).first()
    bag = getattr(row, "settings", None) if row is not None else None
    return bag.get(key) if isinstance(bag, dict) else None


def _set(key: str, value: Any) -> None:
    tenant_id = _tenant()
    if tenant_id:
        settings_service.set_tenant_setting(tenant_id, key, value)
    else:
        settings_service.set_setting(key, value)


def threshold_days(db: Optional[Session] = None) -> int:
    """Days without a word from a host before its backups count as left
    behind (default 30)."""
    try:
        days = int(_get(SETTING_DAYS, db))
    except (TypeError, ValueError):
        return DEFAULT_DAYS
    return days if MIN_DAYS <= days <= MAX_DAYS else DEFAULT_DAYS


def safe_rule(db: Optional[Session] = None) -> str:
    """What a safe removal needs off-site: every snapshot, or the newest."""
    value = _get(SETTING_RULE, db)
    return value if value in RULES else RULE_ALL


def expiry_days(db: Optional[Session] = None) -> int:
    """Days ahead of the cloud copy of a gone host's backups expiring (the
    bucket's lifecycle rule) that the backup managers are warned (default
    30)."""
    try:
        days = int(_get(SETTING_EXPIRY, db))
    except (TypeError, ValueError):
        return DEFAULT_EXPIRY_DAYS
    return days if MIN_DAYS <= days <= MAX_DAYS else DEFAULT_EXPIRY_DAYS


def save_settings(days: int, rule: str, expiry: Optional[int] = None) -> None:
    _set(SETTING_DAYS, int(days))
    _set(SETTING_RULE, rule)
    if expiry is not None:
        _set(SETTING_EXPIRY, int(expiry))


# --- what a policy holds ---------------------------------------------------------


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def _snapshot_dict(snap: models.BackupSnapshot) -> Dict[str, Any]:
    return {
        "name": snap.name,
        "created_at": _iso(snap.created_at),
        "bytes": snap.bytes,
        "unique_bytes": snap.unique_bytes,
        "files": snap.files,
        "signed": bool(snap.signed),
    }


def _hold_dict(hold: models.BackupLegalHold) -> Dict[str, Any]:
    return {
        "id": str(hold.id),
        "snapshot": hold.snapshot,
        "owner": hold.owner,
        "reason": hold.reason,
        "placed_by": hold.placed_by,
        "placed_at": _iso(hold.placed_at),
        "released_by": hold.released_by,
        "released_at": _iso(hold.released_at),
    }


def policy_holds(db: Session, policy: models.BackupPolicy) -> List[Dict[str, Any]]:
    rows = (
        db.query(models.BackupLegalHold)
        .filter(models.BackupLegalHold.policy_id == policy.id)
        .order_by(models.BackupLegalHold.placed_at)
        .all()
    )
    return [_hold_dict(hold) for hold in rows]


def _ledger_bytes(db: Session, target_id: Any, repo_dir: str) -> Optional[int]:
    row = (
        db.query(models.BackupRepositoryUsage.bytes)
        .filter(
            models.BackupRepositoryUsage.target_id == target_id,
            models.BackupRepositoryUsage.repo_dir == repo_dir,
        )
        .first()
    )
    return row[0] if row else None


def repositories(
    db: Session, policy: models.BackupPolicy, host: models.Host
) -> List[Dict[str, Any]]:
    """The policy's repositories still holding snapshots: the current one
    and the one before encryption, each with its snapshots (oldest first)."""
    snaps = (
        db.query(models.BackupSnapshot)
        .filter(
            models.BackupSnapshot.policy_id == policy.id,
            models.BackupSnapshot.gone_at.is_(None),
        )
        .order_by(models.BackupSnapshot.created_at, models.BackupSnapshot.name)
        .all()
    )
    current = jobs.policy_repo_dir(policy, host)
    by_dir: Dict[str, List[Dict[str, Any]]] = {}
    for snap in snaps:
        by_dir.setdefault(jobs.snapshot_repo_dir(snap, host), []).append(
            _snapshot_dict(snap)
        )
    out = []
    for repo_dir, found in by_dir.items():
        is_current = repo_dir == current
        size = policy.repository_bytes if is_current else None
        out.append({
            "repo_dir": repo_dir,
            "snapshots": found,
            "bytes": size if size is not None
            else _ledger_bytes(db, policy.target_id, repo_dir),
            "encrypted": jobs.encrypted(policy) if is_current else False,
        })  # fmt: skip
    return sorted(out, key=lambda r: r["repo_dir"] != current)


def _path(target: Optional[models.BackupTarget], repo_dir: str) -> Optional[str]:
    if target is None or not target.storage_path:
        return None
    return target.storage_path.rstrip("/") + "/" + repo_dir


def _parse(value: Optional[str]) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def _fill(row: models.BackupGoneRepository, repo: Dict[str, Any]) -> None:
    snaps = repo["snapshots"]
    row.snapshots = json.dumps(snaps)
    row.snapshot_count = len(snaps)
    row.oldest_at = _parse(snaps[0]["created_at"]) if snaps else None
    row.newest_at = _parse(snaps[-1]["created_at"]) if snaps else None
    row.newest_snapshot = snaps[-1]["name"] if snaps else None
    row.repository_bytes = repo["bytes"]
    row.encrypted = repo["encrypted"]


def _row_for(db: Session, target_id: Any, repo_dir: str):
    return (
        db.query(models.BackupGoneRepository)
        .filter(
            models.BackupGoneRepository.target_id == target_id,
            models.BackupGoneRepository.repo_dir == repo_dir,
        )
        .first()
    )


def retain_policy(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session,
    policy: models.BackupPolicy,
    host: models.Host,
    reason: str,
    actor: Optional[str],
    now: Optional[datetime] = None,
) -> List[models.BackupGoneRepository]:
    """Keep what the server knows about the policy's repositories before its
    rows go.  The rows, one per repository holding snapshots (its copies on
    other targets are kept too, as rows of their own, not returned)."""
    now = now or jobs.now()
    target = jobs.target_of(db, policy)
    holds = json.dumps(policy_holds(db, policy))
    pool_usage.remember_policy(db, policy)  # still counted on a pool (27.4)
    kept = []
    for repo in repositories(db, policy, host):
        row = _row_for(db, policy.target_id, repo["repo_dir"])
        if row is None:
            row = models.BackupGoneRepository(
                target_id=policy.target_id, repo_dir=repo["repo_dir"]
            )
            db.add(row)
        elif row.status in (REMOVING, CONFIRMING, AWAITING):
            continue  # its removal is under way: leave it be
        row.reason, row.host_id, row.fqdn = reason, host.id, host.fqdn
        row.policy_id = policy.id
        row.storage_host_id = target.storage_host_id if target else None
        row.repository_path = _path(target, repo["repo_dir"])
        row.holds = holds
        row.host_last_seen = host.last_access
        row.storage_abilities = policy.storage_abilities
        row.sysmanage_protected = bool(policy.storage_protects)
        row.retired_at, row.retired_by, row.updated_at = now, actor, now
        row.status, row.notified_at = KEPT, None
        _clear_removal(row)
        _fill(row, repo)
        kept.append(row)
    db.flush()
    # Its copies on other targets stay on storage too (27.3): kept beside
    # these, never returned with them -- a removal of these leaves them be.
    from backend.services import (  # pylint: disable=import-outside-toplevel
        backup_gone_copies,
    )

    backup_gone_copies.retain(db, policy, host, kept, reason, actor, now)
    return kept


def _clear_removal(row: models.BackupGoneRepository) -> None:
    row.removal_mode = row.removal_run_id = row.removal_command_id = None
    row.removal_request_id = row.removal_requested_by = None
    row.removal_requested_at = row.removal_approved_by = None
    row.removal_finished_at = row.removal_message = row.bytes_freed = None


def retain_host(db: Session, host_id: Any, actor: Optional[str] = None) -> int:
    """A host is about to be deleted: keep its backups' record.  How many
    repositories were kept.  Never raises -- the host is deleted either way
    (a savepoint undoes a half-written record)."""
    try:
        with db.begin_nested():
            host = db.get(models.Host, jobs.as_uuid(host_id))
            policy = (
                db.query(models.BackupPolicy)
                .filter(models.BackupPolicy.host_id == jobs.as_uuid(host_id))
                .first()
            )
            if host is None or policy is None:
                return 0
            kept = retain_policy(db, policy, host, DELETED, actor)
    except Exception:  # pylint: disable=broad-except
        logger.exception(
            "Could not keep the backup record of host %s; it is deleted anyway",
            host_id,
        )
        return 0
    if kept:
        logger.warning(
            "Host %s (%s) deleted with %d backup repositories still on storage",
            host.fqdn, host_id, len(kept),
        )  # fmt: skip
    return len(kept)


# --- who owns what -------------------------------------------------------------------


def owned_dirs(db: Session, target_id: Any) -> Set[str]:
    """Every directory a live row names on the target: each policy's current
    and previous repository, off-site copies and moves into it, and a moved
    host's old repository still kept there."""
    out: Set[str] = set()
    rows = (
        db.query(models.BackupPolicy, models.Host)
        .join(models.Host, models.Host.id == models.BackupPolicy.host_id)
        .filter(models.BackupPolicy.target_id == target_id)
        .all()
    )
    for policy, host in rows:
        out.add(jobs.policy_repo_dir(policy, host))
        if policy.previous_repository_dir:
            out.add(policy.previous_repository_dir)
    for model in (models.BackupReplica, models.BackupMove):
        out.update(
            r[0] for r in db.query(model.repo_dir).filter(model.target_id == target_id)
        )
    out.update(
        r[0]
        for r in db.query(models.BackupMove.repo_dir).filter(
            models.BackupMove.from_target_id == target_id,
            models.BackupMove.status.in_(("switched", "retiring")),
        )
    )
    return out


def reclaimed(db: Session, row: models.BackupGoneRepository) -> bool:
    """A live policy names this directory again (the host came back)."""
    return row.repo_dir in owned_dirs(db, row.target_id)


def active_holds(row_or_holds: Any) -> List[Dict[str, Any]]:
    raw = getattr(row_or_holds, "holds", row_or_holds)
    try:
        holds = json.loads(raw) if isinstance(raw, str) else (raw or [])
    except ValueError:
        return []
    return [h for h in holds if isinstance(h, dict) and not h.get("released_at")]


def snapshots_of(row: models.BackupGoneRepository) -> List[Dict[str, Any]]:
    try:
        found = json.loads(row.snapshots or "[]")
    except ValueError:
        return []
    return [s for s in found if isinstance(s, dict)]


def gone_rows(db: Session) -> List[models.BackupGoneRepository]:
    return (
        db.query(models.BackupGoneRepository)
        .order_by(models.BackupGoneRepository.retired_at.desc())
        .all()
    )


# --- silent hosts -------------------------------------------------------------------


def silent_hosts(
    db: Session, now: Optional[datetime] = None, days: Optional[int] = None
) -> List[Tuple[models.BackupPolicy, models.Host]]:
    """Hosts with a backup policy not heard from for more than ``days`` whose
    snapshots are still on storage.  A host never heard from counts from
    when its policy was made."""
    now = now or jobs.now()
    cutoff = now - timedelta(days=days or threshold_days(db))
    rows = (
        db.query(models.BackupPolicy, models.Host)
        .join(models.Host, models.Host.id == models.BackupPolicy.host_id)
        .all()
    )
    out = []
    for policy, host in rows:
        seen = host.last_access or policy.created_at
        if seen is None or seen >= cutoff:
            continue
        has = (
            db.query(models.BackupSnapshot.id)
            .filter(
                models.BackupSnapshot.policy_id == policy.id,
                models.BackupSnapshot.gone_at.is_(None),
            )
            .first()
        )
        if has is not None:
            out.append((policy, host))
    return out


def is_silent(policy: models.BackupPolicy, host: models.Host, now=None) -> bool:
    now = now or jobs.now()
    seen = host.last_access or policy.created_at
    days = threshold_days(object_session(policy))
    return seen is not None and seen < now - timedelta(days=days)
