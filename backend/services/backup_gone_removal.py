# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Removing the backups of a host that is gone (ROADMAP 28.24).

Two ways, in every edition:

* **Safe removal** -- an ordinary confirmation, allowed only when the
  off-site cloud copy holds every snapshot (or the newest, if the admin
  chose that rule) in a complete, verified restore chain
  (``backup_gone_offsite``).  The cloud copy is untouched and stays
  restorable until its own expiry.
* **Removal anyway** -- this deletes the only copy: the operator types the
  host's name to confirm, and with four-eyes approval on (Enterprise
  ``backup_ops_engine``) a second person must approve it first.

Neither goes ahead while a legal hold covers any of the snapshots (holds
survive their host in the record and still bind), nor while a live policy
uses the repository again.  Both are audited, and both are done by the
storage host's agent (``backup_gone_runs``): the server never deletes a file.
A repository whose restate id the server does not know yet is listed first
(``confirming``), then removed.

A long-silent host's backups are removed the same way: its repositories are
recorded (reason ``silent``), and its backup policy is deleted only when the
removal actually starts -- a rejected request leaves the host as it was.
"""

import json
import logging
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_four_eyes as four_eyes
from backend.services import backup_gone as gone
from backend.services import backup_gone_copies as copies
from backend.services import backup_gone_offsite as cover
from backend.services import backup_gone_runs as runs
from backend.services import backup_jobs as jobs

logger = logging.getLogger(__name__)

SAFE, ANYWAY = "safe", "anyway"
MODES = (SAFE, ANYWAY)
KIND = "gone_remove"  # the four-eyes request kind


class RemovalRefused(Exception):
    """A removal that may not go ahead: ``code`` names why."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def expected_name(row: models.BackupGoneRepository) -> str:
    """What the operator types to confirm a removal anyway."""
    return row.fqdn or row.repo_dir


def coverage_of(db: Session, row: models.BackupGoneRepository) -> Dict[str, Any]:
    """The off-site status of one gone repository: the cloud copy, and its
    copies on other targets (``backup_gone_copies``).  A found repository
    has only its newest time: a restore point after it holds every
    snapshot."""
    removed_at = row.removal_finished_at if row.status == gone.REMOVED else None
    snaps = gone.snapshots_of(row)
    others = copies.peers(db, row)
    if snaps or row.newest_at is None:
        found = cover.coverage(
            db, row.target_id, row.repository_path, snaps, removed_at
        )
        return copies.combine(found, snaps, others)
    newest = [{"name": row.newest_snapshot, "created_at": row.newest_at.isoformat()}]
    found = cover.coverage(db, row.target_id, row.repository_path, newest, removed_at)
    found = copies.combine(found, newest, others)
    if found["state"] == cover.ALL:
        found["covered"] = found["total"] = row.snapshot_count or 1
    else:
        found["total"] = row.snapshot_count or 1
    return found


def _storage_host(db: Session, row) -> Optional[models.Host]:
    target = db.get(models.BackupTarget, row.target_id)
    host_id = (target.storage_host_id if target else None) or row.storage_host_id
    return db.get(models.Host, host_id) if host_id else None


def _row_refusal(db: Session, row, mode: str, rule: str) -> Optional[str]:
    if row.status not in gone.REMOVABLE:
        return "busy"
    if row.reason != gone.SILENT and gone.reclaimed(db, row):
        return "reclaimed"
    if gone.active_holds(row):
        return "held"
    if _storage_host(db, row) is None or not row.repository_path:
        return "no_storage_host"
    if not runs.can_destroy(db, row.target_id) or (
        not row.repo_id and not runs.can_list(db, row.target_id)
    ):
        return "needs_agent"
    if mode == SAFE and not cover.satisfies(coverage_of(db, row), rule):
        return "not_covered"
    return None


def refusal(
    db: Session,
    rows: List[models.BackupGoneRepository],
    mode: str,
    confirm_name: Optional[str],
) -> Optional[str]:
    """Why these repositories may not be removed this way, or None."""
    if mode not in MODES or not rows:
        return "nothing"
    rule = gone.safe_rule(db)
    for row in rows:
        code = _row_refusal(db, row, mode, rule)
        if code:
            return code
    if mode == ANYWAY and (confirm_name or "").strip() != expected_name(rows[0]):
        return "name_mismatch"
    return None


def silent_refusal(db: Session, policy, host) -> Optional[str]:
    """A silent host's backups may be removed only while it is silent and
    while nothing of it is on hold (checked before anything is recorded)."""
    if not gone.is_silent(policy, host):
        return "not_silent"
    if gone.active_holds(gone.policy_holds(db, policy)):
        return "held"
    return None


def needs_approval(mode: str) -> bool:
    """Four-eyes (Enterprise): only a removal anyway, when it is on."""
    eng = four_eyes.engine()
    return (
        mode == ANYWAY
        and eng is not None
        and four_eyes.needs_approval(eng, KIND, {"dry_run": False})
    )


def _mark(rows, user, mode: str) -> None:
    now = jobs.now()
    for row in rows:
        gone._clear_removal(row)  # pylint: disable=protected-access
        row.removal_mode = mode
        row.removal_requested_by = user.userid
        row.removal_requested_at = row.updated_at = now


def hold(db: Session, user, rows, mode: str) -> Dict[str, Any]:
    """Hold a removal anyway for a second approver."""
    first = rows[0]
    storage = _storage_host(db, first)
    _mark(rows, user, mode)
    for row in rows:
        row.status = gone.AWAITING
    db.flush()
    held = four_eyes.hold_request(
        db, user, storage, kind=KIND,
        payload={"gone_ids": [str(r.id) for r in rows], "name": expected_name(first),
                 "mode": mode, "repositories": [r.repository_path for r in rows]},
        facts={"dry_run": False},
        audit_text="Removal of the only copy of a gone host's backups requested; "
        "waits for a second approver",
        target={"fqdn": expected_name(first), "path": first.repository_path},
    )  # fmt: skip
    request_id = jobs.as_uuid((held or {}).get("request_id"))
    for row in rows:
        row.removal_request_id = request_id
    db.commit()
    return {"status": gone.AWAITING, "request_id": str(request_id)}


def start(db: Session, user, rows, mode: str, approved_by: Optional[str] = None):
    """Send the removal (or the listing it waits for) to the storage host."""
    if approved_by is None:
        _mark(rows, user, mode)
    for row in rows:
        row.removal_approved_by = approved_by
        if row.reason == gone.SILENT:
            _drop_policy(db, row)
        if row.repo_id:
            dispatch_destroy(db, row)
            continue
        target = db.get(models.BackupTarget, row.target_id)
        scan = runs.queue_scan(db, target, user.userid) if target else None
        row.updated_at = jobs.now()
        if scan is None:
            row.status, row.removal_message = gone.FAILED, "needs_agent"
        else:
            row.status = gone.CONFIRMING
    db.flush()
    return {"status": rows[0].status, "id": str(rows[0].removal_run_id or rows[0].id)}


def _drop_policy(db: Session, row) -> None:
    """A silent host's backups go: its policy (job files, schedule) goes
    first, so nothing captures into the repository being removed."""
    policy = db.get(models.BackupPolicy, row.policy_id) if row.policy_id else None
    if policy is not None:
        logger.warning("Backup policy of silent host %s deleted: its backups are "
                       "being removed", row.fqdn)  # fmt: skip
        db.delete(policy)
        db.flush()


def even_protected(row: models.BackupGoneRepository) -> bool:
    """Whether the storage host may clear what restate protect set: only on
    a repository SysManage's own protect job guarded -- its policy ran it,
    or (found by a scan, its policy long gone) it lies under a SysManage
    target's path and restate says protect guards it.  Anything else
    protected is left alone (restate refuses it)."""
    if row.sysmanage_protected:
        return True
    return row.reason == gone.FOUND and bool(row.protected)


def dispatch_destroy(db: Session, row: models.BackupGoneRepository) -> None:
    """The storage host's agent removes the repository (restate destroy)."""
    if not row.repo_id or not runs.can_destroy(db, row.target_id):
        row.status, row.removal_message = gone.FAILED, "needs_agent"
        row.updated_at = jobs.now()
        return
    storage = _storage_host(db, row)
    target = db.get(models.BackupTarget, row.target_id)
    if storage is None or target is None:
        row.status, row.removal_message = gone.FAILED, "no_storage_host"
        return
    run_id = uuid.uuid4()
    row.removal_run_id, row.storage_host_id = run_id, storage.id
    row.removal_command_id = runs._dispatch(  # pylint: disable=protected-access
        db, storage.id,
        {"run_id": str(run_id), "action": runs.ACTION_DESTROY,
         "repository": row.repository_path, "repo_id": row.repo_id,
         "target_path": target.storage_path,
         "policy_id": str(row.policy_id) if row.policy_id else None,
         "even_protected": even_protected(row)},
    )  # fmt: skip
    row.status, row.removal_message, row.updated_at = gone.REMOVING, None, jobs.now()
    db.flush()
    logger.warning("Removing backup repository %s (%s) of %s from storage host %s",
                   row.repository_path, row.removal_mode, row.fqdn,
                   storage.fqdn)  # fmt: skip


def approved_rows(db: Session, request) -> List[models.BackupGoneRepository]:
    """The rows a held request names, still waiting for it."""
    ids = json.loads(request.body).get("gone_ids") or []
    rows = [db.get(models.BackupGoneRepository, jobs.as_uuid(i)) for i in ids]
    return [
        r for r in rows
        if r is not None and r.status == gone.AWAITING
        and str(r.removal_request_id) == str(request.id)
    ]  # fmt: skip


def _still_open(request) -> bool:
    """A request that may still be approved (or just was)."""
    if request is None or request.status not in ("pending", "approved"):
        return False
    if request.status == "approved":
        return True
    eng = four_eyes.engine()
    if eng is None:
        return False  # a lapse: nobody can approve it any more
    state = eng.request_state(
        {"status": request.status, "requested_at": request.requested_at}, jobs.now()
    )
    return state == "pending"


def settle_requests(db: Session) -> int:
    """Rows whose four-eyes request was rejected, withdrawn or expired are
    kept again; a silent host's record goes (its policy still owns it)."""
    count = 0
    for row in db.query(models.BackupGoneRepository).filter(
        models.BackupGoneRepository.status == gone.AWAITING
    ):
        request = (
            db.get(models.BackupRestoreRequest, row.removal_request_id)
            if row.removal_request_id
            else None
        )
        if _still_open(request):
            continue
        count += 1
        if row.reason == gone.SILENT and gone.reclaimed(db, row):
            db.delete(row)
            continue
        row.status, row.updated_at = gone.KEPT, jobs.now()
        row.removal_message = request.status if request is not None else None
    return count
