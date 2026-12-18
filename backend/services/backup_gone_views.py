# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What the Backups page shows about hosts that are gone (ROADMAP 28.24):
every repository still on storage whose host was deleted (or whose policy
was), the long-silent hosts with backups, the repositories a scan found
that nothing owns, and each one's size, newest snapshot, off-site status
and whether (and how) it may be removed."""

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_gone as gone
from backend.services import backup_gone_copies as copies
from backend.services import backup_gone_offsite as cover
from backend.services import backup_gone_removal as removal
from backend.services import backup_gone_runs as runs
from backend.services import backup_jobs as jobs

# A removed or absent repository stays in the list this long, then only in
# the audit log.
SHOW_DONE_DAYS = 30


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def _json_list(text: Optional[str]) -> List[Any]:
    try:
        value = json.loads(text or "[]")
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def _name(db: Session, target_id: Any) -> Optional[str]:
    target = db.get(models.BackupTarget, target_id) if target_id else None
    return target.name if target is not None else None


def _abilities(db: Session, target_id: Any) -> Dict[str, bool]:
    return {"list": runs.can_list(db, target_id),
            "destroy": runs.can_destroy(db, target_id)}  # fmt: skip


def _removal(row: models.BackupGoneRepository) -> Dict[str, Any]:
    return {
        "mode": row.removal_mode,
        "requested_by": row.removal_requested_by,
        "requested_at": _iso(row.removal_requested_at),
        "approved_by": row.removal_approved_by,
        "finished_at": _iso(row.removal_finished_at),
        "message": row.removal_message,
        "bytes_freed": row.bytes_freed,
        "request_id": str(row.removal_request_id) if row.removal_request_id else None,
    }


def _allowed(db: Session, row, rule: str, offsite: Dict[str, Any]) -> Dict[str, Any]:
    """Which removals the page may offer, and why not."""
    blocked = None
    if row.status not in gone.REMOVABLE:
        blocked = "busy"
    elif gone.active_holds(row):
        blocked = "held"
    elif not runs.can_destroy(db, row.target_id) or (
        not row.repo_id and not runs.can_list(db, row.target_id)
    ):
        blocked = "needs_agent"
    return {
        "blocked": blocked,
        "safe": blocked is None and cover.satisfies(offsite, rule),
        "anyway": blocked is None,
    }


def row_view(db: Session, row: models.BackupGoneRepository, rule: str) -> Dict:
    offsite = removal.coverage_of(db, row)
    return {
        "id": str(row.id),
        "kind": "gone",
        "reason": row.reason,
        "host_id": str(row.host_id) if row.host_id else None,
        "fqdn": row.fqdn,
        "confirm_name": removal.expected_name(row),
        "target_id": str(row.target_id),
        "target": _name(db, row.target_id),
        "repo_dir": row.repo_dir,
        "repository_path": row.repository_path,
        "encrypted": row.encrypted,
        "confirmed": row.confirmed_at is not None,
        "copy_of": str(row.copy_of) if row.copy_of else None,
        "protected": row.protected,
        "host_short_id": row.host_short_id,
        "grants": _json_list(row.grants),
        "snapshot_count": row.snapshot_count,
        "oldest_at": _iso(row.oldest_at),
        "newest_at": _iso(row.newest_at),
        "newest_snapshot": row.newest_snapshot,
        "bytes": row.repository_bytes,
        "last_seen": _iso(row.host_last_seen),
        "since": _iso(row.retired_at),
        "retired_by": row.retired_by,
        "holds": gone.active_holds(row),
        "offsite": offsite,
        "status": row.status,
        "removal": _removal(row),
        "allowed": _allowed(db, row, rule, offsite),
    }


def _silent_path(target, policy, host):
    """Where a silent host's repository lives on its target, if known."""
    if target is None or not target.storage_path:
        return None
    return target.storage_path.rstrip("/") + "/" + jobs.policy_repo_dir(policy, host)


def _silent_blocked(db: Session, policy, holds, pending):
    """Why a silent host's repositories cannot be removed now, or None."""
    if holds:
        return "held"
    if pending:
        return "busy"
    if not runs.can_destroy(db, policy.target_id):
        return "needs_agent"
    return None


def _snapshot_fields(repos, snaps) -> Dict[str, Any]:
    """The snapshot count, oldest/newest and size of a silent host's repositories."""
    sizes = [r["bytes"] for r in repos if r["bytes"] is not None]
    return {
        "snapshot_count": len(snaps),
        "oldest_at": snaps[0]["created_at"] if snaps else None,
        "newest_at": snaps[-1]["created_at"] if snaps else None,
        "newest_snapshot": snaps[-1]["name"] if snaps else None,
        "bytes": sum(sizes) if sizes else None,
    }


def silent_view(db: Session, policy, host, rule: str) -> Dict[str, Any]:
    """One silent host: its repositories as one entry."""
    target = jobs.target_of(db, policy)
    repos = gone.repositories(db, policy, host)
    snaps = [s for r in repos for s in r["snapshots"]]
    snaps.sort(key=lambda s: s.get("created_at") or "")
    path = _silent_path(target, policy, host)
    offsite = copies.combine(
        cover.coverage(db, policy.target_id, path, snaps), snaps,
        copies.live_peers(db, policy),
    )  # fmt: skip
    holds = gone.active_holds(gone.policy_holds(db, policy))
    pending = _pending_for(db, host.id)
    blocked = _silent_blocked(db, policy, holds, pending)
    return {
        "id": str(host.id),
        "kind": "silent",
        "reason": gone.SILENT,
        "host_id": str(host.id),
        "fqdn": host.fqdn,
        "confirm_name": host.fqdn,
        "target_id": str(policy.target_id),
        "target": target.name if target is not None else None,
        "repo_dir": jobs.policy_repo_dir(policy, host),
        "repository_path": path,
        "encrypted": jobs.encrypted(policy),
        "confirmed": None,
        "copy_of": None,
        "protected": None,
        "host_short_id": None,
        "grants": [],
        **_snapshot_fields(repos, snaps),
        "last_seen": _iso(host.last_access),
        "since": _iso(host.last_access or policy.created_at),
        "holds": holds,
        "offsite": offsite,
        "status": pending.status if pending is not None else gone.KEPT,
        "removal": _removal(pending) if pending is not None else None,
        "allowed": {"blocked": blocked,
                    "safe": blocked is None and cover.satisfies(offsite, rule),
                    "anyway": blocked is None},  # fmt: skip
    }


def _pending_for(db: Session, host_id: Any):
    """A silent host's removal waiting for approval or its listing."""
    return (
        db.query(models.BackupGoneRepository)
        .filter(
            models.BackupGoneRepository.host_id == host_id,
            models.BackupGoneRepository.reason == gone.SILENT,
            models.BackupGoneRepository.status.in_((gone.AWAITING, gone.CONFIRMING)),
        )
        .first()
    )


def _shown(db: Session, row, now: datetime) -> bool:
    if row.status in (gone.REMOVED, gone.ABSENT):
        return (now - row.updated_at).days < SHOW_DONE_DAYS
    if row.reason == gone.SILENT and row.status in (gone.AWAITING, gone.CONFIRMING):
        return False  # shown with its silent host until the policy goes
    return not gone.reclaimed(db, row)


def _targets(db: Session) -> List[Dict[str, Any]]:
    out = []
    for target in jobs.targets(db):
        scan = runs.latest_scan(db, target.id)
        out.append({
            "id": str(target.id), "name": target.name,
            "abilities": _abilities(db, target.id),
            "scan": None if scan is None else {
                "id": str(scan.id), "status": scan.status,
                "queued_at": _iso(scan.queued_at), "finished_at": _iso(scan.finished_at),
                "found": scan.found, "unowned": scan.unowned, "message": scan.message,
                "partial": bool(scan.partial),
                "leftovers": len(_json_list(scan.leftovers)),
                "unreadable": _json_list(scan.unreadable)[:20],
            },
        })  # fmt: skip
    return out


def overview(db: Session) -> Dict[str, Any]:
    """Everything the page's card shows."""
    removal.settle_requests(db)
    now = jobs.now()
    rule = gone.safe_rule(db)
    silent = [silent_view(db, p, h, rule) for p, h in gone.silent_hosts(db, now)]
    rows = [row_view(db, r, rule) for r in gone.gone_rows(db) if _shown(db, r, now)]
    return {
        "threshold_days": gone.threshold_days(db),
        "expiry_days": gone.expiry_days(db),
        "safe_rule": rule,
        "four_eyes": removal.needs_approval(removal.ANYWAY),
        "needs": runs.needs(),
        "repositories": rows,
        "silent": silent,
        "targets": _targets(db),
    }
