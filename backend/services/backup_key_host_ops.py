# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Restore, browse, verify and drill a tenant-keyed repository through the
tenant's key host (ROADMAP 28.5; backup_key_host has the design,
backup_key_host_runs the two runs each takes).

What each asks the key host's agent to do (``op``):

* ``list`` -- one directory of a snapshot, from its index;
* ``restore`` -- the files the operator chose, into the key host's own
  staging directory -- or, for the key host's OWN backups only, into place,
  exactly as a restore on the host itself (a restore never writes one
  host's files over another's);
* ``verify`` -- a full-read check of the repository (scheduled verification,
  restore readiness's proof);
* ``drill`` -- a full restore of the newest snapshot that writes nothing:
  every file decrypted and checked against its digest (restore readiness's
  drill proof; a sandbox VM drill would need the key inside the sandbox).
"""

import logging
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_clone as clones
from backend.services import backup_jobs as jobs
from backend.services import backup_key_host as key_host
from backend.services import backup_key_host_runs as runs

logger = logging.getLogger(__name__)


def _common(policy: models.BackupPolicy, target) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    if runs.needs_old_keys(policy):
        out["needs_key"] = True  # released for that one run, never sent here
    if target is not None and getattr(target, "sign_public_key", None):
        out["trusted_key"] = target.sign_public_key
    return out


def restore(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session,
    policy: models.BackupPolicy,
    host: models.Host,
    body,
    signed: bool,
    actor: str,
) -> models.BackupRun:
    """A restore of ``host``'s snapshot decrypted on the key host."""
    keyhost = key_host.key_host_for(db, policy, "restore")
    own = str(keyhost.id) == str(host.id)
    if body.in_place and not own:
        raise key_host.KeyHostRefused(
            "in_place", key_host.in_place_text(str(keyhost.fqdn or "")), 409
        )
    if getattr(body, "packages", False):
        raise key_host.KeyHostRefused("packages", key_host.packages_text(), 409)
    request = {
        "op": "restore",
        "include": list(body.include),
        "exclude": list(body.exclude or []),
        "dry_run": bool(body.dry_run),
        "in_place": bool(body.in_place and own),
        "allow_unverified": not signed,
        **_common(policy, jobs.target_of(db, policy)),
    }
    return runs.queue(db, policy, keyhost, jobs.RESTORE, request, actor,
                      snapshot=body.snapshot)  # fmt: skip


def browse(db: Session, policy: models.BackupPolicy, snapshot: str, path: str,
           actor: str) -> models.BackupRun:  # fmt: skip
    keyhost = key_host.key_host_for(db, policy, "list")
    request = {"op": "list", "path": path or "/", **_common(policy, None)}
    return runs.queue(db, policy, keyhost, jobs.LIST, request, actor,
                      snapshot=snapshot)  # fmt: skip


def verify(db: Session, policy: models.BackupPolicy, stored_action: str = jobs.VERIFY,
           alone: bool = False) -> models.BackupRun:  # fmt: skip
    """A full-read check on the key host.  ``alone``: with the tenant's key
    only -- the read-back of a move onto it, which must fail on any file
    still sealed to an older key."""
    keyhost = key_host.key_host_for(db, policy, "verify")
    request = {"op": "verify", **_common(policy, None)}
    if alone:
        request.pop("needs_key", None)
    return runs.queue(db, policy, keyhost, stored_action, request, jobs.SYSTEM_ACTOR)


def newest_snapshot(db: Session, policy: models.BackupPolicy) -> Optional[str]:
    host = db.get(models.Host, policy.host_id)
    good = clones._good_snapshots(db, policy, host)  # pylint: disable=protected-access
    return str(good[0].name) if good else None


def drill(db: Session, policy: models.BackupPolicy, actor: str) -> models.BackupRun:
    """A restore of the newest snapshot that writes nothing, on the key host."""
    keyhost = key_host.key_host_for(db, policy, "drill")
    name = newest_snapshot(db, policy)
    if name is None:
        raise key_host.KeyHostRefused("no_snapshot", key_host.no_snapshot_text(), 409)
    if jobs.pending(db, policy.id, runs.DRILL):
        raise key_host.KeyHostRefused("busy", key_host.busy_text(), 409)
    request = {"op": "drill", **_common(policy, jobs.target_of(db, policy))}
    return runs.queue(db, policy, keyhost, runs.DRILL, request, actor, snapshot=name)


def latest_drill(
    db: Session, policy: models.BackupPolicy
) -> Optional[models.BackupRun]:
    return jobs.latest_run(db, policy.id, runs.DRILL, statuses=("ok",))
