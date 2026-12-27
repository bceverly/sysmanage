# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Pack checksums an older rekey left stale (ROADMAP 28.18, restate
6.0.0.10 ``rekey_sums``).

Each pack has a ``.sum`` beside it that a keyless ``check --metadata-only``
reads it against.  A rekey rewrites a pack's content; restate up to 6.0.0.9
left the ``.sum`` as it was, so the storage host's keyless check took every
moved pack for a damaged one although its data reads back whole with the
post-quantum key.  From 6.0.0.10 a rekey writes the ``.sum`` itself, and one
run ON THE STORAGE HOST -- ``restate rekey --encrypt-to NEW.pub REPO``, as
root, with the public key alone once every file is post-quantum -- writes
again those an older rekey left.  Never through the proxy: a client there
sees every file rekeyed, sends nothing, and repairs nothing.

So once a rekey has read back with the post-quantum key alone, on a storage
host whose restate says ``rekey_sums``:

1. a dry run there counts the stale checksums (``sums_rewritten``);
2. when there are any, the repair runs (the same job, for real);
3. a keyless check of the repository follows, which now passes.

Each step runs by itself (the checksums are restate's own record of the
pack, nothing about the backup's content changes), and each step's result
is on the host's Encryption panel.  On an older storage host nothing runs;
a failed keyless check there keeps its note (backup_rekey.note_stale_sums).
"""

import json
import logging
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_signing
from backend.websocket.messages import CommandType

logger = logging.getLogger(__name__)

ABILITY = "rekey_sums"  # the storage agent's ability (its restate's feature)
AGENT_ACTION = "rekey_sums"
DRY = "rekey_sums_dry"  # run action of the count; the agent's is rekey_sums
REPAIR = "rekey_sums"
RECHECK = "check"  # the storage host's own keyless check, recorded as such
ACTIONS = (DRY, REPAIR)

(UNSUPPORTED, NOT_YET, MEASURING, FOUND, REPAIRING, REPAIR_FAILED, CHECKING,
 CHECK_FAILED, CLEAN, REPAIRED) = (
    "unsupported", "not_yet", "measuring", "found", "repairing",
    "repair_failed", "checking", "check_failed", "clean", "repaired",
)  # fmt: skip


def supported(policy: models.BackupPolicy) -> bool:
    """The policy's storage host can write the checksums again."""
    return ABILITY in jobs.storage_abilities(policy)


def _since(policy: models.BackupPolicy):
    return getattr(policy, "rekey_checked_at", None)


def _latest(
    db: Session, policy: models.BackupPolicy, action: str, since
) -> Optional[models.BackupRun]:
    if since is None:
        return None
    return (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.policy_id == policy.id,
            models.BackupRun.action == action,
            models.BackupRun.queued_at >= since,
        )
        .order_by(models.BackupRun.queued_at.desc())
        .first()
    )


def _count(run: Any) -> Optional[int]:
    """restate's ``sums_rewritten`` of a finished run, or None."""
    if run is None or not run.result:
        return None
    try:
        data = json.loads(run.result)
    except (TypeError, ValueError):
        return None
    value = data.get("sums_rewritten") if isinstance(data, dict) else None
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _pending(run: Optional[models.BackupRun]) -> bool:
    return run is not None and run.status in jobs.PENDING


def _recheck(db: Session, policy, repair: models.BackupRun):
    """The keyless check queued after ``repair`` (by this flow)."""
    return _latest(db, policy, RECHECK, repair.queued_at)


def _after_repair_phase(db: Session, policy, repair) -> str:
    if _pending(repair):
        return REPAIRING
    if repair.status != "ok":
        return REPAIR_FAILED
    check = _recheck(db, policy, repair)
    if check is None or _pending(check):
        return CHECKING
    return REPAIRED if check.status == "ok" else CHECK_FAILED


def phase(db: Session, policy: models.BackupPolicy) -> str:
    """Where the checksum repair is for the policy's rekeyed repository."""
    since = _since(policy)
    if since is None:
        return NOT_YET
    if not supported(policy):
        return UNSUPPORTED
    repair = _latest(db, policy, REPAIR, since)
    if repair is not None:
        return _after_repair_phase(db, policy, repair)
    dry = _latest(db, policy, DRY, since)
    if dry is None or _pending(dry):
        return MEASURING
    if dry.status != "ok":
        return REPAIR_FAILED
    return FOUND if (_count(dry) or 0) > 0 else CLEAN


def settled(db: Session, policy: models.BackupPolicy) -> bool:
    """The repository's checksums are right again (or never were wrong): a
    keyless check that fails now is real, no note about the rekey."""
    return phase(db, policy) in (CLEAN, REPAIRED, CHECKING, CHECK_FAILED)


def _run_view(run: Optional[models.BackupRun]) -> Optional[Dict[str, Any]]:
    if run is None:
        return None
    return {
        "status": run.status,
        "queued_at": run.queued_at.isoformat() if run.queued_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "message": run.message,
        "sums_rewritten": _count(run),
    }


def view(db: Session, policy: models.BackupPolicy) -> Dict[str, Any]:
    """The checksum repair for the Encryption panel."""
    since = _since(policy)
    repair = _latest(db, policy, REPAIR, since)
    return {
        "state": phase(db, policy),
        "dry_run": _run_view(_latest(db, policy, DRY, since)),
        "repair": _run_view(repair),
        "check": _run_view(_recheck(db, policy, repair) if repair else None),
    }


def _storage(db: Session, policy: models.BackupPolicy) -> Optional[models.Host]:
    target = backup_signing.target_of(db, policy)
    return jobs.storage_host(db, target) if target is not None else None


def _busy(db: Session, policy: models.BackupPolicy) -> bool:
    """A storage job of the repository is on its way (each takes its lock)."""
    actions = ACTIONS + tuple(jobs.STORAGE_ACTIONS)
    return any(jobs.pending(db, policy.id, action) for action in actions)


def _queue(db: Session, policy, storage, action: str, dry_run: bool):
    return jobs._queue(  # pylint: disable=protected-access
        db, policy, storage.id, action, CommandType.BACKUP_RUN,
        {"policy_id": str(policy.id), "action": AGENT_ACTION, "dry_run": dry_run},
        jobs.SYSTEM_ACTOR,
    )  # fmt: skip


def tick(db: Session, policy: models.BackupPolicy) -> bool:
    """Count the stale checksums once after each good read-back, on a
    storage host that can write them again; True when queued."""
    if phase(db, policy) != MEASURING or _latest(db, policy, DRY, _since(policy)):
        return False
    storage = _storage(db, policy)
    if storage is None or _busy(db, policy):
        return False
    _queue(db, policy, storage, DRY, True)
    logger.info("Backup policy %s: counting pack checksums a rekey left stale",
                policy.id)  # fmt: skip
    return True


def _after_dry(db: Session, run: models.BackupRun, policy, _result) -> None:
    found = _count(run)
    if run.status != "ok" or found is None:
        logger.error("Backup policy %s: the count of stale pack checksums ended "
                     "%s: %s", policy.id, run.status, run.message)  # fmt: skip
        return
    if found == 0:
        logger.info("Backup policy %s: no stale pack checksums", policy.id)
        return
    storage = _storage(db, policy)
    if storage is None:
        logger.error("Backup policy %s: %d stale pack checksums and no storage "
                     "host to write them", policy.id, found)  # fmt: skip
        return
    _queue(db, policy, storage, REPAIR, False)
    logger.info("Backup policy %s: writing %d stale pack checksums again",
                policy.id, found)  # fmt: skip


def _after_repair(db: Session, run: models.BackupRun, policy, _result) -> None:
    if run.status != "ok":
        logger.error("Backup policy %s: writing the stale pack checksums ended "
                     "%s: %s", policy.id, run.status, run.message)  # fmt: skip
        return
    storage = _storage(db, policy)
    if storage is None:
        return
    jobs.queue_run(db, policy, storage.id, RECHECK, record={"after_sums": True})
    logger.info("Backup policy %s: %s pack checksums written again; checking "
                "the repository", policy.id, _count(run))  # fmt: skip


AFTER = {DRY: _after_dry, REPAIR: _after_repair}
