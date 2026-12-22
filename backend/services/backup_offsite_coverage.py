# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Is anything on a storage host backed up nowhere? (2026-12-20)

Bryan: "we can't have anything in the fleet that isn't backed up somewhere."
A storage host's own backup (24.13) records its operating system and leaves
out, on purpose, the backups it keeps and its DATA POOLS -- every pool but
the one ``/`` is on (agent ``backup/self_backup.leave_out``).  Only the
off-site cloud copy can cover those.  So, for every storage host:

* ``offsite_missing``   -- no cloud copy at all (or it is turned off): the
  backups it keeps, and its data pools, exist only there.  Not raised when
  another storage host holds a replica of the backups and this one reports
  no ZFS pool;
* ``offsite_frozen``    -- the copy is on but no longer runs (no
  Professional+ license): nothing new goes off-site;
* ``offsite_uncovered`` -- datasets of the backups or the data pools the copy
  does not take (left out by the operator, or an engine too old to send the
  data pools);
* ``offsite_first_copy`` -- datasets the copy takes that have no complete
  copy in the bucket yet (their first full is going, night by night).

The first three are problems: shown in red on the Backups page and on the
storage host's page, counted on the dashboard, and alerted on (24.6).  This
is safety, so it is here, in every edition ("never hold safety hostage");
setting the copy up stays Professional+.
"""

from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_offsite as offsite

MISSING, FROZEN, UNCOVERED, FIRST_COPY = (
    "offsite_missing", "offsite_frozen", "offsite_uncovered", "offsite_first_copy",
)  # fmt: skip
CODES = (MISSING, FROZEN, UNCOVERED, FIRST_COPY)
EXCLUDED, NOT_SENT = "excluded", "not_sent"


def _under(name: str, root: Optional[str]) -> bool:
    return root is not None and (name == root or name.startswith(root + "/"))


def _size(row: Dict[str, Any]) -> int:
    return int(row.get("compressed_bytes") or row.get("send_bytes") or 0)


def _live_fulls(db: Session, copy: models.BackupOffsiteCopy) -> set:
    """Datasets with a full still in the bucket."""
    rows = (
        db.query(models.BackupOffsiteStream.dataset)
        .filter(models.BackupOffsiteStream.copy_id == copy.id,
                models.BackupOffsiteStream.kind == "full",
                models.BackupOffsiteStream.expires_at > offsite.now())  # fmt: skip
        .distinct().all()
    )
    return {r[0] for r in rows}


def _excluded(name: str, exclude: List[str]) -> bool:
    return any(name == d or name.startswith(d + "/") for d in exclude)


def _place(row: Dict[str, Any], exclude: List[str], live: set,
           uncovered: List[Dict[str, Any]], waiting: List[Dict[str, Any]]) -> None:  # fmt: skip
    """One dataset of the data pools or the backups: not in the copy (why),
    still waiting for its first complete full, or covered."""
    if not row.get("in_copy"):
        reason = EXCLUDED if _excluded(row["name"], exclude) else NOT_SENT
        uncovered.append({"name": row["name"], "bytes": _size(row), "reason": reason})
    elif row["name"] not in live:
        going = row.get("full_in_progress") or {}
        waiting.append({"name": row["name"], "bytes": _size(row),
                        "bytes_sent": int(going.get("bytes_sent") or 0)})  # fmt: skip


def copy_coverage(db: Session, copy: models.BackupOffsiteCopy,
                  listed: Optional[Dict[str, Any]]) -> Dict[str, Any]:  # fmt: skip
    """``listed`` is ``backup_offsite.host_datasets``.  Returns ``state``
    (unknown until the storage host has listed its datasets, else covered /
    gaps / first_copy), the datasets backed up nowhere with why
    (``excluded`` by the operator, or ``not_sent`` by this edition or
    engine), and those waiting for their first complete copy."""
    if not listed:
        return {"state": "unknown", "uncovered": [], "first_copy": [],
                "uncovered_bytes": 0, "first_copy_bytes": 0}  # fmt: skip
    exclude = [str(d) for d in offsite.settings_of(copy).get("exclude") or []]
    root = listed.get("storage_dataset")
    live = _live_fulls(db, copy)
    uncovered, waiting = [], []
    for row in listed.get("datasets") or []:
        if row.get("data_pool") or _under(row["name"], root):
            _place(row, exclude, live, uncovered, waiting)
        # else the OS's pool: the storage host's own backup has it
    if uncovered:
        state = "gaps"
    elif waiting:
        state = "first_copy"
    else:
        state = "covered"
    return {
        "state": state, "uncovered": uncovered, "first_copy": waiting,
        "uncovered_bytes": sum(r["bytes"] for r in uncovered),
        "first_copy_bytes": sum(r["bytes"] for r in waiting),
    }  # fmt: skip


def _pools(db: Session, host_id: Any) -> List[str]:
    rows = (
        db.query(models.HardwareComponent)
        .filter(models.HardwareComponent.host_id == host_id,
                models.HardwareComponent.kind == "pool")  # fmt: skip
        .all()
    )
    return sorted({r.name or r.ident for r in rows})


def _copy_of(db: Session, target: models.BackupTarget):
    return (
        db.query(models.BackupOffsiteCopy)
        .filter(models.BackupOffsiteCopy.target_id == target.id)
        .first()
    )


def target_warnings(db: Session, target: models.BackupTarget,
                    storage: Optional[models.Host]) -> List[str]:  # fmt: skip
    """The coverage codes for a target's storage host, worst first."""
    if storage is None:
        return []  # "no storage host" is said already
    copy = _copy_of(db, target)
    if copy is None or not copy.enabled:
        if _pools(db, storage.id) or target.replica_target_id is None:
            return [MISSING]
        return []
    if offsite.engine() is None:
        return [FROZEN]
    found = copy_coverage(db, copy, offsite.host_datasets(db, copy))
    codes = [UNCOVERED] if found["uncovered"] else []
    return codes + ([FIRST_COPY] if found["first_copy"] else [])


def target_detail(db: Session, target: models.BackupTarget,
                  storage: Optional[models.Host]) -> Dict[str, Any]:  # fmt: skip
    """What the warning text names: the pools reported, and the datasets."""
    copy = _copy_of(db, target)
    detail: Dict[str, Any] = {"pools": _pools(db, storage.id) if storage else [],
                              "copy": copy is not None and bool(copy.enabled)}  # fmt: skip
    if copy is not None:
        detail.update(copy_coverage(db, copy, offsite.host_datasets(db, copy)))
    return detail


def for_storage_host(db: Session, host: models.Host) -> List[Dict[str, Any]]:
    """For the host's own page: each target it is the storage host of, with
    its coverage codes and what they name (empty for any other host)."""
    found = []
    for target in jobs.targets(db):
        if str(getattr(target, "storage_host_id", "") or "") != str(host.id):
            continue
        codes = target_warnings(db, target, host)
        if codes:
            found.append({"target_id": str(target.id), "target": target.name,
                          "codes": codes, "detail": target_detail(db, target, host)})  # fmt: skip
    return found
