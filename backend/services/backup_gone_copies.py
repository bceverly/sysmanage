# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backups of hosts that are gone: their copies on another target (ROADMAP
28.24, off-site copies are 27.3).

A host's off-site copy is a restate repository on another target, kept by
that target's storage host (``backup_replica``).  Its row cascades away with
the host's policy, but the copy stays on storage -- so, like the host's own
repository, it is kept as a gone row: the target, the directory, the
snapshots the copy's storage host last listed (its du, or each copy as it
was made -- restate copies a snapshot's packs only after checking each
against its checksum), the size and the holds, with ``copy_of`` naming the
row of the repository it copies.

A copy counts toward a safe removal the way the cloud copy does: a snapshot
is safe when the cloud copy holds it in a complete, verified restore chain,
OR a copy on another target -- still on storage, and not itself being
removed -- lists it.  The other way round too: while the host's own
repository is there, it covers the copy.  Removing one leaves the other
without that cover, which is what the page then says.
"""

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_gone as gone
from backend.services import backup_gone_offsite as cover
from backend.services import backup_jobs as jobs

# A copy in one of these is still on storage and counts.
COUNTS = (gone.KEPT, gone.FAILED, gone.AWAITING, gone.CONFIRMING)


def _stamp(name: str) -> Optional[str]:
    """When a snapshot was taken, from its name (restate's UTC stamp)."""
    try:
        return datetime.strptime(name[:16], "%Y%m%dT%H%M%SZ").isoformat()
    except (TypeError, ValueError):
        return None


def _names(text: Optional[str]) -> List[str]:
    try:
        value = json.loads(text or "[]")
    except ValueError:
        return []
    return (
        sorted(n for n in value if isinstance(n, str))
        if isinstance(value, list)
        else []
    )


def _fill(row, replica: models.BackupReplica, names: List[str]) -> None:
    snaps = [{"name": n, "created_at": _stamp(n), "bytes": None,
              "unique_bytes": None, "files": None, "signed": False}
             for n in names]  # fmt: skip
    row.snapshots = json.dumps(snaps)
    row.snapshot_count = len(snaps)
    row.oldest_at = gone._parse(
        snaps[0]["created_at"]
    )  # pylint: disable=protected-access
    row.newest_at = gone._parse(
        snaps[-1]["created_at"]
    )  # pylint: disable=protected-access
    row.newest_snapshot = names[-1]
    row.repository_bytes = replica.repository_bytes


def retain(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session,
    policy: models.BackupPolicy,
    host: models.Host,
    kept: List[models.BackupGoneRepository],
    reason: str,
    actor: Optional[str],
    now: datetime,
) -> List[models.BackupGoneRepository]:
    """Keep each of the policy's copies on another target that holds a
    snapshot, beside the host's own rows (``kept``).  The copy rows."""
    current = jobs.policy_repo_dir(policy, host)
    primary = next(
        (r for r in kept if r.repo_dir == current), kept[0] if kept else None
    )
    out = []
    for replica in db.query(models.BackupReplica).filter(
        models.BackupReplica.policy_id == policy.id
    ):
        names = _names(replica.snapshots)
        if not names:
            continue
        row = gone._row_for(  # pylint: disable=protected-access
            db, replica.target_id, replica.repo_dir
        )
        if row is None:
            row = models.BackupGoneRepository(
                target_id=replica.target_id, repo_dir=replica.repo_dir
            )
            db.add(row)
        elif row.status in (gone.REMOVING, gone.CONFIRMING, gone.AWAITING):
            continue
        holder = db.get(models.BackupTarget, replica.target_id)
        row.reason, row.host_id, row.fqdn = reason, host.id, host.fqdn
        row.policy_id, row.copy_of = policy.id, primary.id if primary else None
        row.storage_host_id = holder.storage_host_id if holder else None
        row.repository_path = gone._path(  # pylint: disable=protected-access
            holder, replica.repo_dir
        )
        row.holds = (
            primary.holds if primary else json.dumps(gone.policy_holds(db, policy))
        )
        row.host_last_seen = host.last_access
        row.storage_abilities = replica.abilities
        # The copy's storage host protects it after each copy (27.3).
        row.sysmanage_protected = True
        row.encrypted = jobs.encrypted(policy)
        row.retired_at, row.retired_by, row.updated_at = now, actor, now
        row.status, row.notified_at = gone.KEPT, None
        gone._clear_removal(row)  # pylint: disable=protected-access
        _fill(row, replica, names)
        out.append(row)
    db.flush()
    return out


# --- counting them toward a safe removal ---------------------------------------


def peers(db: Session, row: models.BackupGoneRepository) -> List[Dict[str, Any]]:
    """The other repositories of the same backups still on storage: the
    copies of this one, or -- for a copy -- the one it copies and its other
    copies."""
    found = []
    query = db.query(models.BackupGoneRepository)
    if row.copy_of:
        found += query.filter(
            (models.BackupGoneRepository.id == row.copy_of)
            | (models.BackupGoneRepository.copy_of == row.copy_of)
        ).all()
    found += query.filter(models.BackupGoneRepository.copy_of == row.id).all()
    return [_peer(db, p.target_id, p.repo_dir, gone.snapshots_of(p))
            for p in found if p.id != row.id and p.status in COUNTS]  # fmt: skip


def live_peers(db: Session, policy: models.BackupPolicy) -> List[Dict[str, Any]]:
    """A silent host's copies on other targets (its policy is still here)."""
    return [
        _peer(db, r.target_id, r.repo_dir, [{"name": n} for n in _names(r.snapshots)])
        for r in db.query(models.BackupReplica).filter(
            models.BackupReplica.policy_id == policy.id
        )
    ]


def _peer(db: Session, target_id: Any, repo_dir: str, snaps: List[Dict]) -> Dict:
    holder = db.get(models.BackupTarget, target_id)
    return {
        "target_id": str(target_id),
        "target": holder.name if holder is not None else None,
        "repo_dir": repo_dir,
        "names": {s.get("name") for s in snaps if s.get("name")},
    }


def combine(
    found: Dict[str, Any], snapshots: List[Dict[str, Any]], others: List[Dict]
) -> Dict[str, Any]:
    """The cloud copy's coverage (``backup_gone_offsite.coverage``) with the
    copies on other targets counted in: a snapshot either holds is safe."""
    out = dict(found)
    out["copies"] = [
        {"target_id": p["target_id"], "target": p["target"], "repo_dir": p["repo_dir"],
         "covered": sum(1 for s in snapshots if s.get("name") in p["names"])}
        for p in others
    ]  # fmt: skip
    if not others or not snapshots:
        return out
    cloud = {p.get("name"): p for p in found.get("snapshots") or []}
    per = []
    for snap in snapshots:
        name = snap.get("name")
        in_cloud = bool((cloud.get(name) or {}).get("covered"))
        on_copy = any(name in p["names"] for p in others)
        entry = dict(cloud.get(name) or {"name": name, "point": None, "until": None})
        entry.update({"covered": in_cloud or on_copy, "copy": on_copy})
        per.append(entry)
    out["snapshots"] = per
    out["covered"] = sum(1 for p in per if p["covered"])
    out["total"] = len(per)
    out["state"] = cover._state(per)  # pylint: disable=protected-access
    return out
