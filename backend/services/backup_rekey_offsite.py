# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The off-site cloud copy after a post-quantum rekey (ROADMAP 28.18).

The cloud copy (backup_offsite*) sends the storage host's ZFS datasets --
each host's repository among them -- to S3 as ``zfs send`` streams, a full
and then nightly incrementals, every object under Object Lock and expired by
the bucket's lifecycle rule.  A rekey rewrites the head of every file it
moves (packs, snapshot indexes, the chunk key, re-signed signatures), so on
the storage host each is a new file, and:

* the next nightly incremental carries every rewritten file again (about
  the dry run's ``bytes``), kept for the incremental retention;
* the streams uploaded BEFORE the rekey still hold the files wrapped to the
  older RSA keys.  Nothing can delete them sooner than their retention: the
  storage host's credentials have no delete right and Object Lock
  (compliance mode) refuses it -- the lifecycle rule removes each on its
  own date, which this module states (``old_until``);
* optionally, once the rekey read back with the post-quantum key alone, a
  NEW FULL of the repository's dataset starts a chain that holds no older
  wrapping at all, so the newest restore points need none of the old
  streams.  It is asked for by an administrator after seeing its cost
  (``request_full``); the plan then puts the dataset first among the night's
  fulls until a full taken after the read-back has landed.

The cost is stated before anyone starts anything: before the rekey (its
dialog carries the estimate, and ``backup_rekey.start`` refuses without an
acknowledgment when the repository is in a cloud copy) and before the new
full.  Prices come from ``offsite_prices`` (the one table).  Nothing has to
be read back from an archive class -- the storage host sends the rekeyed
repository itself -- so the retrieval cost is zero; and as nothing is
deleted early, so is the early-deletion charge.  What deleting the older
streams NOW would cost is shown as well, from their recorded ages, so
nobody is tempted to do it by hand with an administrator's key.

Safety ("never hold safety hostage"): nothing here holds the copy back --
incrementals keep going every night, during and after the rekey; restores
of the older streams keep working with the older keys, which the policy
keeps (rotation never retires a policy key); after a license lapse the copy
is frozen as before and the estimate is still shown.
"""

import logging
import posixpath
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_offsite as offsite
from backend.services import offsite_prices as prices

logger = logging.getLogger(__name__)

# Full-request states.
NONE, REQUESTED, UPLOADING, FAILED, DONE, FROZEN = (
    "none",
    "requested",
    "uploading",
    "failed",
    "done",
    "frozen",
)
_RUN_FAILED = (offsite.FAILED, offsite.PARTIAL, offsite.INTERRUPTED)


class OffsiteFullRefused(Exception):
    """A new off-site full cannot be asked for now; ``code`` says why."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _target(db: Session, policy: models.BackupPolicy):
    return jobs.target_of(db, policy)


def cloud_copy(
    db: Session, policy: models.BackupPolicy
) -> Optional[models.BackupOffsiteCopy]:
    """The enabled cloud copy of the storage host the policy's repository
    is on, or None."""
    target = _target(db, policy)
    if target is None:
        return None
    copy = (
        db.query(models.BackupOffsiteCopy)
        .filter(models.BackupOffsiteCopy.target_id == target.id)
        .first()
    )
    return copy if copy is not None and copy.enabled else None


def repository_path(db: Session, policy: models.BackupPolicy) -> Optional[str]:
    """The repository's directory on the storage host (as the agent builds
    it: the target's storage path joined with the repository dir)."""
    target = _target(db, policy)
    host = db.get(models.Host, policy.host_id) if policy.host_id else None
    if target is None or host is None or not target.storage_path:
        return None
    return posixpath.normpath(
        posixpath.join(target.storage_path, jobs.policy_repo_dir(policy, host))
    )


def _contains(mountpoint: str, path: str) -> bool:
    mount = (mountpoint or "").rstrip("/") or "/"
    if not mount.startswith("/"):
        return False  # legacy, none, a volume's "-"
    return path == mount or path.startswith(mount.rstrip("/") + "/")


def dataset_of(
    db: Session, copy: models.BackupOffsiteCopy, policy: models.BackupPolicy
) -> Optional[Dict[str, Any]]:
    """The dataset the copy sends that holds the repository (the deepest
    mountpoint containing it), as the storage host last listed it, or None
    when the copy does not take it (or nothing was listed yet)."""
    path = repository_path(db, policy)
    listed = offsite.host_datasets(db, copy)
    if path is None or not listed:
        return None
    holding = [
        row
        for row in listed.get("datasets") or []
        if _contains(str(row.get("mountpoint") or ""), path)
    ]
    if not holding:
        return None
    row = max(holding, key=lambda r: len(str(r.get("mountpoint") or "")))
    if not row.get("in_copy"):
        return None
    return dict(row, shared=str(row.get("mountpoint") or "").rstrip("/") != path)


def covers(db: Session, policy: models.BackupPolicy) -> bool:
    """Whether an enabled cloud copy sends the policy's repository."""
    copy = cloud_copy(db, policy)
    return copy is not None and dataset_of(db, copy, policy) is not None


def _size(row: Dict[str, Any]) -> int:
    return int(row.get("compressed_bytes") or row.get("send_bytes") or 0)


def _retention(copy: Any, rows) -> Dict[str, int]:
    """Days a new full and an incremental are kept: the engine's classes,
    else (a lapse) what the bucket's newest streams were given, never below
    the class's billed minimum."""
    floor = prices.minimum_days(copy.storage_class)
    module = offsite.engine()
    if module is not None:
        try:
            days = module.offsite_retention(
                module.offsite_settings(offsite.settings_of(copy)), copy.storage_class
            )
            return {
                "full": int(days["monthly"]),
                "incremental": int(days["incremental"]),
            }
        except (ValueError, TypeError, KeyError) as error:
            logger.warning("off-site copy %s: no retention classes: %s", copy.id, error)
    full = [r.retention_days for r in rows if r.kind == "full"]
    incremental = [r.retention_days for r in rows if r.kind != "full"]
    return {
        "full": max([floor] + full[-1:]),
        "incremental": max([floor] + incremental[-1:]),
    }


def _part_count(copy: Any, size: int) -> int:
    part_mib = offsite.settings_of(copy).get("part_mib") or 256
    try:
        part = max(16, int(part_mib)) << 20
    except (TypeError, ValueError):
        part = 256 << 20
    return max(1, -(-int(size) // part)) if size else 0


def _rewrapped(preview: Optional[Dict[str, Any]], dataset_bytes: int):
    """(bytes the rekey rewrites, from the dry run?): the dry run's bytes
    left to rewrap, else the whole dataset (an upper bound)."""
    value = (preview or {}).get("bytes")
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value, True
    return dataset_bytes, False


def _old_streams(rows, before: Optional[datetime]) -> List[Any]:
    if before is None:
        return list(rows)
    return [r for r in rows if r.created_at < before]


def _early_deletion(copy, rows, at: datetime) -> float:
    return sum(
        prices.early_deletion_usd(
            r.storage_class or copy.storage_class,
            int(r.bytes_stored or 0),
            (at - r.uploaded_at).total_seconds() / 86400,
        )
        for r in rows
    )


def estimate(
    db: Session,
    policy: models.BackupPolicy,
    preview: Optional[Dict[str, Any]] = None,
    at: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """What the rekey and a new full cost in the cloud copy, or None when
    the repository is in no cloud copy.  ``preview`` is the dry run's
    result (bytes left to rewrap and their ages)."""
    copy: Any = cloud_copy(db, policy)
    row = dataset_of(db, copy, policy) if copy is not None else None
    if row is None:
        return None
    at = at or offsite.now()
    storage_class = str(copy.storage_class)
    rows = [r for r in offsite.streams(db, copy.id) if r.dataset == row["name"]]
    days = _retention(copy, rows)
    dataset_bytes = _size(row)
    rewrapped, measured = _rewrapped(preview, dataset_bytes)
    old = _old_streams(rows, getattr(policy, "rekey_checked_at", None))
    full_parts = _part_count(copy, dataset_bytes)
    return {
        "copy_id": str(copy.id),
        "dataset": row["name"],
        "shared": bool(row.get("shared")),
        "storage_class": storage_class,
        "object_lock": bool(copy.object_lock),
        "minimum_days": prices.minimum_days(storage_class),
        "priced_at": prices.PRICED_AT,
        "usd_per_tb_month": round(prices.storage_price(storage_class) * 1000, 2),
        # what tonight's incremental sends again after the rekey
        "rewrapped_bytes": rewrapped,
        "rewrapped_measured": measured,
        "incremental_days": days["incremental"],
        "incremental_usd": round(
            prices.stored_usd(storage_class, rewrapped, days["incremental"])
            + prices.puts_usd(storage_class, _part_count(copy, rewrapped)),
            2,
        ),
        # a new full of the dataset (optional, after the read-back)
        "full_bytes": dataset_bytes,
        "full_days": days["full"],
        "full_usd": round(
            prices.stored_usd(storage_class, dataset_bytes, days["full"])
            + prices.puts_usd(storage_class, full_parts),
            2,
        ),
        # nothing is thawed: the storage host sends the rekeyed repository
        "retrieval_usd": 0.0,
        # nothing is deleted before its retention
        "early_deletion_usd": 0.0,
        "old_streams": len(old),
        "old_bytes": sum(int(r.bytes_stored or 0) for r in old),
        "old_until": _iso(max((r.expires_at for r in old), default=None)),
        "delete_now_usd": round(_early_deletion(copy, old, at), 2),
    }


def _iso(when: Optional[datetime]) -> Optional[str]:
    return when.isoformat() if when is not None else None


def _first_after(rows, kind: Optional[str], since: datetime):
    found = [
        r for r in rows if r.created_at >= since and (kind is None or r.kind == kind)
    ]
    return min(found, key=lambda r: r.uploaded_at) if found else None


def _last_run(db: Session, copy, since: Any):
    return (
        db.query(models.BackupOffsiteRun)
        .filter(
            models.BackupOffsiteRun.copy_id == copy.id,
            models.BackupOffsiteRun.action == offsite.UPLOAD,
            models.BackupOffsiteRun.queued_at >= since,
        )
        .order_by(models.BackupOffsiteRun.queued_at.desc())
        .first()
    )


def _full_state(db: Session, policy, copy, full, since: Optional[datetime]):
    """(state, message) of the new full asked for at ``since``."""
    if full is not None:
        return DONE, None
    if since is None:
        return NONE, None
    if offsite.engine() is None:
        return FROZEN, None
    run = _last_run(db, copy, since)
    if run is not None and run.status in offsite.PENDING:
        return UPLOADING, None
    if run is not None and run.status in _RUN_FAILED:
        return FAILED, run.message or copy.last_error
    return REQUESTED, None


def follow_up(db: Session, policy: models.BackupPolicy) -> Optional[Dict[str, Any]]:
    """After the rekey read back with the post-quantum key alone: whether
    the changed files went off-site yet (the first stream after the
    read-back), and where a new full is."""
    checked = getattr(policy, "rekey_checked_at", None)
    asked = getattr(policy, "rekey_offsite_full_at", None)
    copy: Any = cloud_copy(db, policy)
    row = dataset_of(db, copy, policy) if copy is not None else None
    if checked is None or row is None:
        return None
    rows = [r for r in offsite.streams(db, copy.id) if r.dataset == row["name"]]
    synced = _first_after(rows, None, checked)
    full = _first_after(rows, "full", checked)
    state, message = _full_state(db, policy, copy, full, asked)
    return {
        "synced_at": _iso(synced.uploaded_at) if synced is not None else None,
        "full_state": state,
        "full_requested_at": _iso(asked),
        "full_done_at": _iso(full.uploaded_at) if full is not None else None,
        "message": message,
        "last_error": copy.last_error,
    }


def request_full(db: Session, policy: models.BackupPolicy, now: datetime) -> None:
    """An administrator asks for a new full of the repository's dataset,
    having seen its cost: only after the read-back, only while the copy
    runs (Professional+), and not twice at once."""
    if policy.rekey_checked_at is None:
        raise OffsiteFullRefused("not_checked")
    copy = cloud_copy(db, policy)
    if copy is None or dataset_of(db, copy, policy) is None:
        raise OffsiteFullRefused("no_cloud_copy")
    if offsite.engine() is None:
        raise OffsiteFullRefused("no_engine")
    found = follow_up(db, policy) or {}
    if found.get("full_state") in (REQUESTED, UPLOADING):
        raise OffsiteFullRefused("busy")
    policy.rekey_offsite_full_at = now  # type: ignore[assignment]  # classic Column attribute; a datetime at runtime


def forced_fulls(db: Session, copy: models.BackupOffsiteCopy) -> List[str]:
    """The datasets of this copy a new full was asked for and has not
    landed yet, oldest request first: the plan puts them first among the
    night's fulls."""
    target_id = copy.target_id
    wanted: List[str] = []
    policies = (
        db.query(models.BackupPolicy)
        .filter(
            models.BackupPolicy.rekey_offsite_full_at.isnot(None),
            models.BackupPolicy.rekey_checked_at.isnot(None),
        )
        .order_by(models.BackupPolicy.rekey_offsite_full_at)
        .all()
    )
    for policy in policies:
        target = _target(db, policy)
        if target is None or str(target.id) != str(target_id):
            continue
        found = follow_up(db, policy)
        row = dataset_of(db, copy, policy)
        if found is None or row is None or found["full_state"] == DONE:
            continue
        if row["name"] not in wanted:
            wanted.append(row["name"])
    return wanted


def apply_to_plan(
    db: Session, copy: models.BackupOffsiteCopy, params: Dict[str, Any]
) -> List[str]:
    """Put the asked-for fulls into one upload's parameters: first among
    the planned fulls (a dataset with a base still gets its incremental
    that night), or -- an older engine's unplanned run -- by leaving out
    its base, which makes the agent send a full.  Returns them.  Working
    them out never stops the night's upload: a failure is logged and the
    plan goes as it was."""
    try:
        forced = forced_fulls(db, copy)
    except (ValueError, TypeError, KeyError) as error:
        logger.error(
            "off-site copy %s: the new fulls after a rekey were not planned: %s",
            copy.id,
            error,
        )
        return []
    if not forced:
        return []
    if params.get("planned"):
        params["fulls"] = forced + [
            n for n in params.get("fulls") or [] if n not in forced
        ]
    else:
        params["bases"] = {
            n: b for n, b in (params.get("bases") or {}).items() if n not in forced
        }
    logger.info(
        "off-site copy %s: new fulls after a post-quantum rekey: %s",
        copy.id,
        ", ".join(forced),
    )
    return forced
