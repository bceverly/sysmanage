# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The storage host's side of backups of hosts that are gone (ROADMAP 28.24).

Two jobs, both ``backup_run`` commands to the target's storage host, each
tracked here rather than as a ``backup_run`` row (that row needs a live
policy, and these repositories have none):

* ``list_repositories`` -- restate ``repos`` over the target's storage path
  (restate 5.6.0.0): every restate repository there with its identity, size,
  snapshot count, oldest and newest, whether it is encrypted and whether
  ``protect`` guards it (protected snapshots, or an append-only top).
  restate records no machine id, and an encrypted repository names no host
  (``hosts`` empty, ``summaries_unread`` > 0), so a repository is known by
  SysManage's own layout (``<fqdn>-<first 8 hex of the host id>``, a suffix
  such as ``-enc`` after it), the restate-proxy clients granted it, and its
  restate id, which a removal must name.  Repositories no live row owns
  become ``found`` rows (hosts deleted before 28.24); a kept row the listing
  lacks is ``absent`` -- unless the listing is partial (restate exit 3: some
  directory could not be read), when nothing is taken as absent.  A removal
  cut off part way is a ``leftover``: its row is failed (partly removed) and
  the next removal finishes it.
* ``destroy_repository`` -- restate ``destroy REPO --confirm <repo id>``:
  the storage host's agent takes the client's restate-proxy grant away
  first, then restate removes the whole repository under its prune lock
  (busy while a capture, restore, prune or proxy session holds it: the
  removal fails and may simply be asked again).  A repository SysManage's
  own protect job guarded goes with ``even_protected``.  A ZFS dataset or
  btrfs subvolume of its own goes with it.  The server never deletes a
  file itself.

Both need the storage host to say it can (storage abilities ``repo_list``
and ``repo_destroy``, reported by an agent whose restate has the commands).
The message contract (sent / answered):

``list_repositories``: ``{"run_id", "action", "path"}`` ->
``backup_result {"run_id", "action", "status", "exit", "result":
{"repositories": [{"path", "id", "format", "encrypted", "post_quantum",
"snapshots", "oldest", "oldest_time", "newest", "newest_time", "bytes",
"files", "protected", "protected_snapshots", "append_only", "hosts",
"newest_host", "summaries_unread", "grants"}], "leftovers": [{"path",
"id"}], "unreadable": [{"path", "error"}], "partial"}}`` (restate's own
fields, passed through).

``destroy_repository``: ``{"run_id", "action", "repository", "repo_id",
"target_path", "policy_id", "even_protected"}`` -> ``backup_result
{"run_id", "action", "status", "result": {"repo_id", "bytes_freed",
"snapshots", "files", "resumed", "kind", "already_gone",
"grants_removed", "forgot"}}`` (``status`` ``ok``, or ``failed`` with
``result.reason`` -- ``busy`` (``retryable``), ``partly_removed`` (with
``left_at``), ``protected``, ``not_that_repository``, ``unreadable``,
``refused``, ``command_failed`` -- and ``result.errors``).  A command the
agent refuses answers ``{"success": false, "error": text, "reason": code}``
as any backup command does.
"""

import json
import logging
import posixpath
import re
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_gone as gone
from backend.services import backup_jobs as jobs
from backend.services import backup_pool_usage as pool_usage
from backend.services import config_mgmt_dispatch
from backend.websocket.messages import CommandType

logger = logging.getLogger(__name__)

# Storage abilities (backup_jobs.STORAGE_ABILITIES): the agent reports each
# only when its restate has the command.
ABILITY_LIST = "repo_list"
ABILITY_DESTROY = "repo_destroy"
ACTION_LIST = "list_repositories"
ACTION_DESTROY = "destroy_repository"
# The first releases that carry them (the UI names them).
RESTATE_VERSION_NEEDED: Optional[str] = "5.6.0.0"
AGENT_VERSION_NEEDED: Optional[str] = "3.16.1.0"
# A job with no answer for this long is failed (the agent was gone).
SILENT_HOURS = 24
_NAME = re.compile(r"^[^/\x00]{1,255}\Z")
# SysManage's layout: <fqdn>-<first 8 hex of the host id>[-suffix].
_LAYOUT = re.compile(r"^(?P<fqdn>.+)-(?P<short>[0-9a-f]{8})(?:-[a-z0-9]+)?\Z")
# What restate names a repository while removing it.
STAGING = ".restate-destroying-"
BUSY, PARTLY = "busy", "partly_removed"


def abilities(db: Session, target_id: Any) -> List[str]:
    """What the target's storage host offers, as any live policy there last
    heard it or as the gone rows there recorded (a target whose hosts are
    all gone has no live policy left)."""
    found = set(jobs.target_storage_abilities(db, target_id) or [])
    for (text,) in db.query(models.BackupGoneRepository.storage_abilities).filter(
        models.BackupGoneRepository.target_id == target_id,
        models.BackupGoneRepository.storage_abilities.isnot(None),
    ):
        found.update(jobs._json_strings(text))  # pylint: disable=protected-access
    return sorted(found)


def can_list(db: Session, target_id: Any) -> bool:
    return ABILITY_LIST in abilities(db, target_id)


def can_destroy(db: Session, target_id: Any) -> bool:
    return ABILITY_DESTROY in abilities(db, target_id)


def needs() -> Dict[str, Optional[str]]:
    return {"restate": RESTATE_VERSION_NEEDED, "agent": AGENT_VERSION_NEEDED}


def _dispatch(db: Session, host_id: Any, params: Dict[str, Any]) -> str:
    return config_mgmt_dispatch.queue_command(
        db, host_id, CommandType.BACKUP_RUN, params
    )


# --- the scan ----------------------------------------------------------------------


def pending_scan(db: Session, target_id: Any) -> Optional[models.BackupRepositoryScan]:
    return (
        db.query(models.BackupRepositoryScan)
        .filter(
            models.BackupRepositoryScan.target_id == target_id,
            models.BackupRepositoryScan.status.in_(jobs.PENDING),
        )
        .first()
    )


def latest_scan(db: Session, target_id: Any) -> Optional[models.BackupRepositoryScan]:
    return (
        db.query(models.BackupRepositoryScan)
        .filter(models.BackupRepositoryScan.target_id == target_id)
        .order_by(models.BackupRepositoryScan.queued_at.desc())
        .first()
    )


def queue_scan(
    db: Session, target: models.BackupTarget, actor: str
) -> Optional[models.BackupRepositoryScan]:
    """Ask the storage host to list the target's repositories (one at a
    time).  None when it cannot: no storage host, or no ``repo_list``."""
    if not target.storage_host_id or not target.storage_path:
        return None
    if not can_list(db, target.id):
        return None
    running = pending_scan(db, target.id)
    if running is not None:
        return running
    run_id = uuid.uuid4()
    scan = models.BackupRepositoryScan(
        id=run_id, target_id=target.id, storage_host_id=target.storage_host_id,
        status=jobs.QUEUED, queued_at=jobs.now(), requested_by=actor,
    )  # fmt: skip
    db.add(scan)
    db.flush()
    scan.command_id = _dispatch(db, target.storage_host_id, {
        "run_id": str(run_id), "action": ACTION_LIST,
        "path": posixpath.normpath(target.storage_path),
    })  # fmt: skip
    logger.info("Listing the backup repositories on target %s", target.id)
    return scan


def _repo_name(base: str, entry: Any) -> Optional[str]:
    """The directory name of one listed repository directly under ``base``."""
    path = entry.get("path") if isinstance(entry, dict) else None
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    path = posixpath.normpath(path)
    name = posixpath.basename(path)
    if posixpath.dirname(path) != base or not _NAME.match(name):
        return None
    return name


def _int(value: Any) -> Optional[int]:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _time(value: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value)).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def layout(repo_dir: str) -> Dict[str, Optional[str]]:
    """``{"fqdn", "short"}`` from SysManage's directory layout, or Nones."""
    match = _LAYOUT.match(repo_dir or "")
    if match is None or repo_dir.startswith("."):
        return {"fqdn": None, "short": None}
    return {"fqdn": match.group("fqdn"), "short": match.group("short")}


def _strings(value: Any) -> List[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def _confirm(row: models.BackupGoneRepository, entry: Dict[str, Any], now) -> None:
    repo_id = entry.get("id")
    row.repo_id = str(repo_id)[:128] if repo_id else row.repo_id
    row.confirmed_at = now
    row.repository_bytes = _int(entry.get("bytes")) or row.repository_bytes
    if isinstance(entry.get("encrypted"), bool):
        row.encrypted = entry["encrypted"]
    row.protected = entry.get("protected") is True or entry.get("append_only") is True
    if isinstance(entry.get("grants"), list):
        row.grants = json.dumps(sorted(_strings(entry["grants"])))
    if row.status == gone.ABSENT:
        row.status = gone.KEPT
    row.updated_at = now


def _identity(name: str, entry: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """Who a found repository was: the host restate's newest summary names
    (none where it is encrypted), else SysManage's layout."""
    found = layout(name)
    host = entry.get("newest_host")
    if isinstance(host, str) and host:
        found["fqdn"] = host
    return found


def _found(db: Session, target, name: str, entry: Dict[str, Any], now):
    """A repository nothing owns and the server never knew about."""
    who = _identity(name, entry)
    newest = entry.get("newest")
    row = models.BackupGoneRepository(
        reason=gone.FOUND, target_id=target.id, repo_dir=name,
        fqdn=who["fqdn"][:255] if who["fqdn"] else None,
        host_short_id=who["short"], storage_host_id=target.storage_host_id,
        repository_path=posixpath.join(posixpath.normpath(target.storage_path), name),
        snapshots="[]", snapshot_count=_int(entry.get("snapshots")),
        oldest_at=_time(entry.get("oldest_time")),
        newest_at=_time(entry.get("newest_time")),
        newest_snapshot=newest[:255] if isinstance(newest, str) else None,
        holds="[]", retired_at=now, status=gone.KEPT, updated_at=now,
    )  # fmt: skip
    db.add(row)
    _confirm(row, entry, now)
    logger.warning(
        "Backup repository %s on target %s belongs to no host", name, target.id
    )
    return row


def _rows(db: Session, target_id: Any) -> Dict[str, models.BackupGoneRepository]:
    return {
        r.repo_dir: r
        for r in db.query(models.BackupGoneRepository).filter(
            models.BackupGoneRepository.target_id == target_id
        )
    }


def _leftovers(db: Session, target, items: List[Any], now) -> Set[str]:
    """Removals cut off part way: the row they were is failed, partly
    removed (the next removal finishes it); one nothing names becomes a found
    row of its own, so it can be finished too.  The directories that are
    therefore still there in part."""
    base = posixpath.normpath(target.storage_path)
    rows = _rows(db, target.id)
    by_id = {r.repo_id: r for r in rows.values() if r.repo_id}
    there: Set[str] = set()
    for item in items:
        name = _repo_name(base, item)
        repo_id = item.get("id") if isinstance(item, dict) else None
        if name is None or not isinstance(repo_id, str) or not repo_id:
            continue
        row = by_id.get(repo_id) or rows.get(name)
        if row is None:
            row = _found(db, target, name, {"id": repo_id}, now)
        there.update((name, row.repo_dir))
        if row.status == gone.REMOVING:
            continue
        row.status, row.removal_message = gone.FAILED, PARTLY
        row.updated_at = now
        logger.error("Backup repository %s on target %s was partly removed; what "
                     "is left is %s", row.repo_dir, target.id, name)  # fmt: skip
    return there


def _record_unowned(db: Session, target, rows: Dict, name: str, entry, now) -> None:
    """Confirm (or add) the row for a listed repository nobody owns."""
    if name in rows:
        if rows[name].status != gone.REMOVED:
            _confirm(rows[name], entry, now)
    else:
        rows[name] = _found(db, target, name, entry, now)


def _mark_absent(db: Session, target, rows: Dict, seen: Set[str], now) -> None:
    """Rows not in a complete listing are absent now."""
    for name, row in rows.items():
        if name not in seen and row.status in (gone.KEPT, gone.FAILED,
                                               gone.CONFIRMING):  # fmt: skip
            row.status, row.updated_at = gone.ABSENT, now
            pool_usage.removed(db, target.id, name)


def _listed(db: Session, target, result: Dict[str, Any], now) -> Dict[str, int]:
    base = posixpath.normpath(target.storage_path)
    owned = gone.owned_dirs(db, target.id)
    rows = _rows(db, target.id)
    seen, unowned = set(), 0
    for entry in result["repositories"]:
        name = _repo_name(base, entry)
        if name is None:
            continue
        seen.add(name)
        if name in owned:
            continue
        unowned += 1
        _record_unowned(db, target, rows, name, entry, now)
    lefts = _leftovers(db, target, _list(result.get("leftovers")), now)
    seen |= lefts
    if not result.get("partial"):
        _mark_absent(db, target, rows, seen, now)
    db.flush()
    return {"found": len(seen), "unowned": unowned, "leftovers": len(lefts)}


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def note_listing(db: Session, target_id: Any, names: Set[str]) -> int:
    """The storage host listed the target's directory (with any storage
    job's report): a kept repository no longer in it is absent -- removed
    by hand, or never made -- and one listed again is kept again.  How many
    changed."""
    changed, now = 0, jobs.now()
    for row in db.query(models.BackupGoneRepository).filter(
        models.BackupGoneRepository.target_id == target_id,
        models.BackupGoneRepository.status.in_((gone.KEPT, gone.FAILED, gone.ABSENT)),
    ):
        listed = row.repo_dir in names
        if listed and row.status == gone.ABSENT:
            row.status, row.updated_at = gone.KEPT, now
            changed += 1
        elif not listed and row.status != gone.ABSENT:
            row.status, row.updated_at = gone.ABSENT, now
            changed += 1
            logger.info("Gone host's backup repository %s is no longer on target %s",
                        row.repo_dir, target_id)  # fmt: skip
    return changed


def _scan_result(db: Session, scan, payload: Dict[str, Any]) -> None:
    now = jobs.now()
    scan.finished_at = now
    result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    repos = result.get("repositories")
    target = db.get(models.BackupTarget, scan.target_id)
    if payload.get("status") != "ok" or not isinstance(repos, list) or target is None:
        scan.status = "failed"
        scan.message = _message(payload, result)
        _confirming_failed(db, scan.target_id, scan.message)
        logger.error("Repository scan of target %s failed: %s", scan.target_id,
                     scan.message)  # fmt: skip
        return
    counts = _listed(db, target, result, now)
    scan.status, scan.found, scan.unowned = "ok", counts["found"], counts["unowned"]
    scan.partial = bool(result.get("partial"))
    scan.leftovers = json.dumps(_list(result.get("leftovers"))[:200])
    scan.unreadable = json.dumps(_list(result.get("unreadable"))[:200])
    if scan.partial:
        logger.warning("Repository scan of target %s is incomplete: restate could "
                       "not read %d directories", scan.target_id,
                       len(_list(result.get("unreadable"))))  # fmt: skip
    # Removals waiting for the repository's id go on now.
    from backend.services import (  # pylint: disable=import-outside-toplevel
        backup_gone_removal as removal,
    )

    for row in db.query(models.BackupGoneRepository).filter(
        models.BackupGoneRepository.target_id == scan.target_id,
        models.BackupGoneRepository.status == gone.CONFIRMING,
    ):
        if row.repo_id:
            removal.dispatch_destroy(db, row)
        else:  # not in the listing (or in a directory restate could not read)
            row.status, row.removal_message = gone.FAILED, "not_listed"
            row.removal_finished_at = row.updated_at = now


def _confirming_failed(db: Session, target_id: Any, message: Optional[str]) -> None:
    for row in db.query(models.BackupGoneRepository).filter(
        models.BackupGoneRepository.target_id == target_id,
        models.BackupGoneRepository.status == gone.CONFIRMING,
    ):
        row.status, row.removal_message = gone.FAILED, (message or "")[:1000] or None
        row.removal_finished_at = row.updated_at = jobs.now()


def _message(payload: Dict[str, Any], result: Dict[str, Any]) -> Optional[str]:
    errors = result.get("errors")
    text = (
        "; ".join(str(e) for e in errors)
        if isinstance(errors, list) and errors
        else result.get("reason") or payload.get("message") or payload.get("status")
    )
    return str(text)[:1000] if text else None


# --- the removal's answer ---------------------------------------------------------


def _destroy_result(db: Session, row, payload: Dict[str, Any]) -> None:
    now = jobs.now()
    result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    row.removal_finished_at = row.updated_at = now
    if payload.get("status") == "ok":
        row.status, row.removal_message = gone.REMOVED, None
        row.bytes_freed = _int(result.get("bytes_freed"))
        pool_usage.removed(db, row.target_id, row.repo_dir)
        logger.warning("Backup repository %s of %s removed from storage (%s%s)",
                       row.repo_dir, row.fqdn, row.removal_mode,
                       ", already gone" if result.get("already_gone") else "")  # fmt: skip
        _audit(db, row, "Backups of a gone host removed from storage")
        return
    row.status = gone.FAILED
    reason = result.get("reason")
    if reason == BUSY:
        # A capture, restore, prune or proxy session held the repository's
        # lock: nothing was removed, and asking again later is all it takes.
        row.removal_message = BUSY
        logger.warning("Backup repository %s is busy on its storage host; its "
                       "removal may be asked again", row.repo_dir)  # fmt: skip
    elif reason == PARTLY:
        row.removal_message = PARTLY
        logger.error("Backup repository %s was partly removed (what is left: %s); "
                     "asking again finishes it", row.repo_dir,
                     result.get("left_at"))  # fmt: skip
    else:
        row.removal_message = _message(payload, result)
        logger.error("Backup repository %s was not removed: %s", row.repo_dir,
                     row.removal_message)  # fmt: skip
    _audit(db, row, "Removing the backups of a gone host failed")


def _audit(db: Session, row, description: str) -> None:
    # pylint: disable=import-outside-toplevel
    from backend.services.audit_service import (  # noqa: PLC0415
        ActionType,
        AuditService,
        EntityType,
        Result,
    )

    AuditService.log(
        db=db,
        action_type=ActionType.DELETE,
        entity_type=EntityType.BACKUP,
        entity_id=str(row.host_id) if row.host_id else None,
        entity_name=row.fqdn or row.repo_dir,
        description=description,
        result=Result.SUCCESS if row.status == gone.REMOVED else Result.FAILURE,
        details={"repository": row.repository_path, "mode": row.removal_mode,
                 "bytes_freed": row.bytes_freed, "message": row.removal_message},
        commit=False,
    )  # fmt: skip


def _owner(db: Session, run_id: Any):
    key = jobs.as_uuid(run_id)
    if key is None:
        return None
    scan = db.get(models.BackupRepositoryScan, key)
    if scan is not None:
        return scan
    return (
        db.query(models.BackupGoneRepository)
        .filter(models.BackupGoneRepository.removal_run_id == key)
        .first()
    )


def record_result(db: Session, host_id: Any, payload: Dict[str, Any]) -> bool:
    """A ``backup_result`` for one of these jobs: True when it was ours."""
    owner = _owner(db, payload.get("run_id"))
    if owner is None:
        return False
    if str(owner.storage_host_id) != str(host_id):
        logger.warning("Gone-backup result from host %s for another host's job",
                       host_id)  # fmt: skip
        return True
    if isinstance(owner, models.BackupRepositoryScan):
        if owner.status in jobs.PENDING:
            _scan_result(db, owner, payload)
    elif owner.status == gone.REMOVING:
        _destroy_result(db, owner, payload)
    return True


def record_command_result(db: Session, message_data: Dict[str, Any]) -> bool:
    """The agent's answer to the command itself: a refusal fails the job."""
    command_id = message_data.get("command_id")
    if not command_id:
        return False
    owner = (
        db.query(models.BackupRepositoryScan)
        .filter(models.BackupRepositoryScan.command_id == str(command_id))
        .first()
    ) or (
        db.query(models.BackupGoneRepository)
        .filter(models.BackupGoneRepository.removal_command_id == str(command_id))
        .first()
    )
    if owner is None:
        return False
    error = message_data.get("error")
    if message_data.get("success") and not error:
        if (
            isinstance(owner, models.BackupRepositoryScan)
            and owner.status == jobs.QUEUED
        ):
            owner.status = jobs.RUNNING
        return True
    text = str(error or "agent_error")[:1000]
    if isinstance(owner, models.BackupRepositoryScan):
        if owner.status in jobs.PENDING:
            owner.status, owner.message, owner.finished_at = "failed", text, jobs.now()
            _confirming_failed(db, owner.target_id, text)
    elif owner.status == gone.REMOVING:
        owner.status, owner.removal_message = gone.FAILED, text
        owner.removal_finished_at = owner.updated_at = jobs.now()
        _audit(db, owner, "Removing the backups of a gone host failed")
    return True


def fail_silent(db: Session, now: datetime) -> int:
    """A scan or a removal with no answer for a day failed (the storage host
    was gone); the operator may try again."""
    cutoff = now - timedelta(hours=SILENT_HOURS)
    count = 0
    for scan in db.query(models.BackupRepositoryScan).filter(
        models.BackupRepositoryScan.status.in_(jobs.PENDING),
        models.BackupRepositoryScan.queued_at < cutoff,
    ):
        scan.status, scan.message, scan.finished_at = "failed", "no_answer", now
        _confirming_failed(db, scan.target_id, "no_answer")
        count += 1
    for row in db.query(models.BackupGoneRepository).filter(
        models.BackupGoneRepository.status == gone.REMOVING,
        models.BackupGoneRepository.updated_at < cutoff,
    ):
        row.status, row.removal_message = gone.FAILED, "no_answer"
        row.removal_finished_at = row.updated_at = now
        count += 1
    return count
