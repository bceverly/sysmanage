# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Is a gone host's repository in the off-site cloud copy (ROADMAP 28.24)?

The cloud copy (27.3) sends the storage host's ZFS datasets to the bucket as
``zfs send`` streams -- whole datasets, not restate snapshots.  A restate
snapshot taken at T is in the bucket when a stream of the dataset holding
its repository was made from a ZFS snapshot taken at or after T (the
snapshot was never pruned: it is still in the record) and that stream's
restore chain is complete: every incremental back to a full is recorded,
none has expired, all under one key.  That is the "completed, verified"
copy: the agent records a stream only once every part is uploaded with its
SHA-256, and ``backup_offsite_runs.chain`` refuses an incomplete chain the
same way when a restore is planned.

Each covered snapshot is restorable until its best chain's earliest
expiry -- the bucket's lifecycle rule deletes by age, whatever happens to
the local repository, and nothing on the server drops a stream's record.
A restore needs no host: it rebuilds the dataset (with the repository in
it) on any storage host, by the cloud copy's own Restore.
"""

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_offsite as offsite

ALL, NEWEST, SOME, NONE, UNKNOWN = "all", "newest", "some", "none", "unknown"


def _parse(value: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(value)).replace(tzinfo=None)
    except (TypeError, ValueError):
        return None


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def dataset_for(db: Session, copy: models.BackupOffsiteCopy, path: str):
    """``(dataset name, in the copy)`` holding ``path`` -- the dataset with
    the longest mount point above it -- or None when the storage host has
    not reported its datasets yet."""
    listed = offsite.host_datasets(db, copy)
    if not listed:
        return None
    best = None
    for item in listed["datasets"]:
        mount = (item.get("mountpoint") or "").rstrip("/")
        if not mount or not (path == mount or path.startswith(mount + "/")):
            continue
        if best is None or len(mount) > len(best[2]):
            best = (item["name"], bool(item.get("in_copy")), mount)
    return (best[0], best[1]) if best else None


def _chain_expiry(rows: Dict[str, Any], stream) -> Optional[datetime]:
    """The earliest expiry along ``stream``'s chain back to a full, or None
    when the chain is broken or spans two keys."""
    expiry, current, keys = None, stream, set()
    while current is not None:
        keys.add(current.key_id)
        expiry = (
            current.expires_at if expiry is None else min(expiry, current.expires_at)
        )
        if current.kind == "full":
            return expiry if len(keys) == 1 else None
        current = rows.get(current.base_snapshot)
    return None


def points(db: Session, copy: models.BackupOffsiteCopy, dataset: str) -> List[Dict]:
    """The dataset's complete restore points: the ZFS snapshot, when it was
    taken and until when its whole chain stays in the bucket."""
    streams = [s for s in offsite.streams(db, copy.id) if s.dataset == dataset]
    rows = offsite.by_snapshot(
        streams
    )  # a rolling full wins over its night's incremental
    out = []
    for stream in streams:
        until = _chain_expiry(rows, stream)
        if until is not None:
            out.append(
                {
                    "point": stream.snapshot,
                    "taken_at": stream.created_at,
                    "until": until,
                }
            )
    return out


def _best(found: List[Dict], taken: Optional[datetime], before: Optional[datetime]):
    """The restore point holding a snapshot taken at ``taken`` that stays in
    the bucket longest (made before ``before``, the local removal)."""
    if taken is None:
        return None
    usable = [
        p for p in found
        if p["taken_at"] >= taken and (before is None or p["taken_at"] <= before)
    ]  # fmt: skip
    return max(usable, key=lambda p: p["until"]) if usable else None


def _state(per: List[Dict[str, Any]]) -> str:
    if not per:
        return UNKNOWN
    covered = [p["covered"] for p in per]
    if all(covered):
        return ALL
    if covered[-1]:
        return NEWEST
    return SOME if any(covered) else NONE


def _empty(state: str, **extra) -> Dict[str, Any]:
    out = {"state": state, "copy": False, "dataset": None, "covered": 0,
           "total": 0, "until": None, "lock_verified": None, "snapshots": []}  # fmt: skip
    out.update(extra)
    return out


def coverage(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session,
    target_id: Any,
    path: Optional[str],
    snapshots: List[Dict[str, Any]],
    removed_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """How much of a repository's ``snapshots`` (oldest first) the cloud copy
    holds.  ``state``: all / newest (only the newest and maybe some others)
    / some / none / unknown (nothing to compare: no snapshots, or the
    storage host has not listed its datasets)."""
    copy = (
        db.query(models.BackupOffsiteCopy)
        .filter(models.BackupOffsiteCopy.target_id == target_id)
        .first()
    )
    total = len(snapshots)
    if copy is None or not path:
        return _empty(NONE if total else UNKNOWN, total=total)
    found = dataset_for(db, copy, path)
    if found is None:
        return _empty(UNKNOWN, copy=True, total=total)
    dataset, in_copy = found
    if not in_copy:
        return _empty(NONE, copy=True, dataset=dataset, total=total, excluded=True)
    restore_points = points(db, copy, dataset)
    per = []
    for snap in snapshots:
        best = _best(restore_points, _parse(snap.get("created_at")), removed_at)
        per.append({
            "name": snap.get("name"), "covered": best is not None,
            "point": best["point"] if best else None,
            "until": _iso(best["until"]) if best else None,
        })  # fmt: skip
    untils = [p["until"] for p in per if p["until"]]
    return {
        "state": _state(per),
        "copy": True,
        "dataset": dataset,
        "covered": sum(1 for p in per if p["covered"]),
        "total": total,
        "until": min(untils) if untils else None,
        "lock_verified": copy.lock_verified,
        "snapshots": per,
    }


def satisfies(cover: Dict[str, Any], rule: str) -> bool:
    """Whether a safe removal may go ahead under the admin's rule."""
    if rule == NEWEST:
        return cover["state"] in (ALL, NEWEST)
    return cover["state"] == ALL


def summary_json(cover: Dict[str, Any]) -> str:
    """A small form kept with an audit entry."""
    return json.dumps({k: cover.get(k) for k in ("state", "dataset", "covered",
                                                 "total", "until")})  # fmt: skip
