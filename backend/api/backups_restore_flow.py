# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Sending a restore, once it has been checked and (with four-eyes approval,
27.2) approved.  One path for both: ``POST /host/{id}/backup-restore`` when
no approval is needed, and the approval of a held request -- so an approved
restore is exactly the restore that was asked for."""

from typing import Any, Dict, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_key_host as key_host
from backend.services import backup_key_host_ops as key_host_ops
from backend.services import backup_replicas as replicas
from backend.services import backup_views as views
from backend.services.audit_service import EntityType


def perform(  # pylint: disable=too-many-arguments
    db: Session,
    current_user,
    host: models.Host,
    policy: models.BackupPolicy,
    body,
    approved_by: Optional[str] = None,
) -> Dict[str, Any]:
    """Queue the restore ``body`` describes; the caller has checked the host,
    the policy and the body.  ``approved_by``: the second person who
    approved it (four-eyes), recorded in the audit entry."""
    # pylint: disable-next=import-outside-toplevel
    from backend.api.backups import (
        _audit,
        _readable_repository,
        _restore_audit_text,
        key_needed,
    )

    offsite = None
    if getattr(body, "offsite", False):
        # The copy is asked, not this site's catalog: the snapshot may be
        # one this site's storage no longer has (a site loss).
        offsite = replicas.readable(db, policy, body.snapshot)
        snapshot = _catalog(db, policy, body.snapshot, live=False)
        where = replicas.repository_of(offsite, policy, host)
    else:
        snapshot = _catalog(db, policy, body.snapshot, live=True)
        if snapshot is None:
            raise HTTPException(status_code=404, detail=_("Snapshot not found"))
        where = _readable_repository(snapshot, policy, host)
    signed = bool(snapshot and snapshot.signed)
    # Only a real restore needs the operator to accept an unsigned snapshot: a
    # preview (dry run) writes nothing on the host (Bryan, 2026-10-30).
    if not signed and not body.dry_run and not body.acknowledge_unsigned:
        raise HTTPException(
            status_code=409,
            detail=_("This snapshot is not signed; confirm to restore it anyway"),
        )
    if offsite is None and key_host.routes(policy, where):
        # The tenant's own key (28.5): decrypted on its key host.
        return _through_key_host(db, current_user, host, policy, body, signed,
                                 approved_by)  # fmt: skip
    run = jobs.queue_restore(
        db,
        policy,
        host,
        body.snapshot,
        body.include,
        body.dry_run,
        allow_unverified=not signed,
        actor=current_user.userid,
        exclude=body.exclude,
        in_place=body.in_place,
        previous=where == jobs.PREVIOUS,
        needs_key=key_needed(where, policy),
        packages=body.packages,
        offsite=str(offsite.id) if offsite else None,
    )
    details = {
        "run_id": str(run.id),
        "snapshot": body.snapshot,
        **({"offsite_target_id": str(offsite.target_id)} if offsite else {}),
        "include": body.include,
        "exclude": body.exclude,
        "dry_run": body.dry_run,
        "in_place": body.in_place,
        "packages": body.packages,
        "unsigned_acknowledged": not signed and body.acknowledge_unsigned,
    }
    if approved_by:
        details["approved_by"] = approved_by
    _audit(
        db,
        current_user,
        EntityType.HOST,
        host.id,
        host.fqdn,
        _restore_audit_text(body),
        details,
    )
    db.commit()
    out = views.run_dict(run)
    out["in_place"] = body.in_place
    out["staging_path"] = None if body.in_place else jobs.staging_dir(run.id)
    return out


def _catalog(db: Session, policy, name: str, live: bool):
    """The snapshot's catalog row (``live``: not yet pruned), or None."""
    query = db.query(models.BackupSnapshot).filter(
        models.BackupSnapshot.policy_id == policy.id,
        models.BackupSnapshot.name == name,
    )
    if live:
        query = query.filter(models.BackupSnapshot.gone_at.is_(None))
    return query.order_by(models.BackupSnapshot.seen_at.desc()).first()


def _through_key_host(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session, current_user, host: models.Host, policy: models.BackupPolicy,
    body, signed: bool, approved_by: Optional[str],
) -> Dict[str, Any]:  # fmt: skip
    """The restore of a repository on the tenant's own key, decrypted on its
    key host (backup_key_host): files land in the key host's staging
    directory, or in place for the key host's own backups."""
    # pylint: disable-next=import-outside-toplevel
    from backend.api.backups import _audit, _restore_audit_text

    try:
        run = key_host_ops.restore(db, policy, host, body, signed, current_user.userid)
    except key_host.KeyHostRefused as refused:
        raise HTTPException(
            status_code=refused.status, detail=refused.detail
        ) from refused
    keyhost = db.get(models.Host, run.host_id)
    details = {
        "run_id": str(run.id), "snapshot": body.snapshot, "include": body.include,
        "exclude": body.exclude, "dry_run": body.dry_run, "in_place": body.in_place,
        "key_host_id": str(run.host_id), "key_host": getattr(keyhost, "fqdn", None),
        "unsigned_acknowledged": not signed and body.acknowledge_unsigned,
    }  # fmt: skip
    if approved_by:
        details["approved_by"] = approved_by
    _audit(db, current_user, EntityType.HOST, host.id, host.fqdn,
           _restore_audit_text(body) + " (on the key host)", details)  # fmt: skip
    db.commit()
    out = views.run_dict(run)
    out["in_place"] = bool(body.in_place)
    out["staging_path"] = None if body.in_place else jobs.staging_dir(run.id)
    out["key_host"] = {"id": str(run.host_id), "fqdn": getattr(keyhost, "fqdn", None)}
    return out
