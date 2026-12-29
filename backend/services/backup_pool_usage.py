# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What a tenant holds on the operator's backup storage pool (ROADMAP 27.4).

Usage used to be the sum of the sizes its LIVE rows carry -- each policy's
current repository, its off-site copies, moves still copying in.  Deleting a
host's backup policy deleted that row, but the repository stayed on the pool:
the lab read 0 bytes used while 162,928,242 remained (2026-12-04), a way
around any quota.  A host moving to another target, or encryption starting a
new repository, left its old repository uncounted the same way.

So every repository's size is also kept in ``backup_repository_usage``, by
target and directory, whatever row it came from.  A repository no live row
names any more still counts at its last size until it is actually gone:

* the storage host lists the target's directory with each report, and a
  repository no longer in it stops counting (it counts again if it is listed
  again);
* a move's old repository the storage host removed (``retire``) stops
  counting at once.

A live row's own size always wins; its ledger row is refreshed each pass.
"""

import logging
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_jobs as jobs

logger = logging.getLogger(__name__)

Key = Tuple[str, str]
MAX_ENTRIES = 4096
_NAME = re.compile(r"^[^/\x00]{1,255}\Z")


def _key(target_id: Any, repo_dir: Any) -> Key:
    return (str(target_id), str(repo_dir))


def _live(db: Session, target_ids: List[Any]) -> Dict[Key, Dict[str, Any]]:
    """Every repository a live row names on these targets: its size (None
    while unsized) and whose it is."""
    out: Dict[Key, Dict[str, Any]] = {}
    rows = (
        db.query(models.BackupPolicy, models.Host)
        .join(models.Host, models.Host.id == models.BackupPolicy.host_id)
        .filter(models.BackupPolicy.target_id.in_(target_ids))
        .all()
    )
    for policy, host in rows:
        out[_key(policy.target_id, jobs.policy_repo_dir(policy, host))] = {
            "bytes": policy.repository_bytes, "policy_id": policy.id,
            "host_id": policy.host_id,
        }  # fmt: skip
    copies = db.query(models.BackupReplica).filter(
        models.BackupReplica.target_id.in_(target_ids)
    )
    moves = db.query(models.BackupMove).filter(
        models.BackupMove.target_id.in_(target_ids),
        models.BackupMove.switched_at.is_(None),
    )
    for row in list(copies) + list(moves):
        out.setdefault(
            _key(row.target_id, row.repo_dir),
            {"bytes": row.repository_bytes, "policy_id": row.policy_id,
             "host_id": None},
        )  # fmt: skip
    return out


def _ledger(db: Session, target_ids: List[Any]) -> Dict[Key, Any]:
    rows = (
        db.query(models.BackupRepositoryUsage)
        .filter(models.BackupRepositoryUsage.target_id.in_(target_ids))
        .all()
    )
    return {_key(r.target_id, r.repo_dir): r for r in rows}


def _remember(db: Session, ledger, key: Key, live: Dict[str, Any], now) -> None:
    """A live repository's size into the ledger (only when it changed)."""
    row = ledger.get(key)
    if row is None:
        row = models.BackupRepositoryUsage(
            target_id=jobs.as_uuid(key[0]), repo_dir=key[1], measured_at=now
        )
        db.add(row)
        ledger[key] = row
    elif row.bytes == live["bytes"] and row.gone_at is None:
        return
    row.bytes = live["bytes"]
    row.policy_id = live["policy_id"]
    row.host_id = live["host_id"] or row.host_id
    row.measured_at = now
    row.gone_at = None


def total(
    db: Session, target_ids: List[Any], now: Optional[datetime] = None
) -> Optional[int]:
    """Bytes the tenant holds on these targets: every live repository at its
    own size, and every repository left behind at its last size until it is
    gone.  0 with nothing there; None while nothing is sized."""
    if not target_ids:
        return 0
    now = now or jobs.now()
    live = _live(db, target_ids)
    ledger = _ledger(db, target_ids)
    values: List[Optional[int]] = []
    for key, entry in live.items():
        if entry["bytes"] is not None:
            _remember(db, ledger, key, entry, now)
            values.append(entry["bytes"])
        elif key in ledger and ledger[key].gone_at is None:
            values.append(ledger[key].bytes)  # re-created: its old size
        else:
            values.append(None)
    for key, row in ledger.items():
        if key not in live and row.gone_at is None and row.bytes is not None:
            values.append(row.bytes)
    if not values:
        return 0
    known = [int(v) for v in values if v is not None]
    return sum(known) if known else None


def remember_policy(db: Session, policy: models.BackupPolicy) -> Optional[str]:
    """Keep a policy's repository counted before its row goes (Delete backup
    policy): the data stays where it is.  The directory, when it is on a
    target."""
    host = db.get(models.Host, policy.host_id)
    if host is None:
        return None
    repo_dir = jobs.policy_repo_dir(policy, host)
    key = _key(policy.target_id, repo_dir)
    ledger = _ledger(db, [policy.target_id])
    entry = {"bytes": policy.repository_bytes, "policy_id": policy.id,
             "host_id": policy.host_id}  # fmt: skip
    if policy.repository_bytes is not None or key not in ledger:
        _remember(db, ledger, key, entry, jobs.now())
    return repo_dir


def removed(db: Session, target_id: Any, repo_dir: str) -> None:
    """The storage host removed this repository (a move's ``retire``)."""
    row = _ledger(db, [target_id]).get(_key(target_id, repo_dir))
    if row is not None and row.gone_at is None:
        row.gone_at = jobs.now()


def clean_entries(entries: Any) -> Optional[List[str]]:
    """The storage host's listing of a target's directory, or None when it
    sent none (an older agent) or something unusable."""
    if not isinstance(entries, list) or len(entries) > MAX_ENTRIES:
        return None
    if not all(isinstance(e, str) and _NAME.match(e) for e in entries):
        return None
    return entries


def _gone(row, listed: Iterable[str], now) -> bool:
    """Apply one listing to one ledger row; True when it just went."""
    if row.repo_dir in listed:
        row.gone_at = None
        return False
    if row.gone_at is not None:
        return False
    row.gone_at = now
    return True


def reconcile_listing(
    db: Session, run: models.BackupRun, policy: models.BackupPolicy, entries: Any
) -> int:
    """A storage host's report listed its target's directory: repositories no
    longer in it stop counting.  How many just went.  A listing that lacks
    the reporting policy's own repository, which holds snapshots, is not
    trusted (an unmounted dataset lists nothing) and changes nothing."""
    listed = clean_entries(entries)
    target = jobs.target_of(db, policy) if policy is not None else None
    if (
        listed is None
        or target is None
        or str(target.storage_host_id) != str(run.host_id)
    ):
        return 0
    host = db.get(models.Host, policy.host_id)
    own = jobs.policy_repo_dir(policy, host) if host is not None else None
    if own not in listed and jobs.current_repository_has_snapshots(db, policy):
        logger.warning(
            "Storage host %s listed target %s without repository %s; listing ignored",
            run.host_id, target.id, own,
        )  # fmt: skip
        return 0
    now, went = jobs.now(), 0
    names = set(listed)
    # Backups of hosts that are gone (28.24): one no longer there is absent.
    from backend.services import (
        backup_gone_runs,
    )  # pylint: disable=import-outside-toplevel

    backup_gone_runs.note_listing(db, target.id, names)
    for row in _ledger(db, [target.id]).values():
        if _gone(row, names, now):
            went += 1
            logger.info(
                "Backup repository %s is no longer on target %s; it no longer "
                "counts against the quota", row.repo_dir, target.id,
            )  # fmt: skip
    return went
