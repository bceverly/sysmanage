# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Operator-blind backup keys for tenants (ROADMAP 28.5, MULTITENANT_SAAS).

``GET /backups/tenant-key`` -- the tenant's own backup key (public half),
its earlier keys, its sealed escrow copy if any, and the operator's escrow
public key to seal one to.  ``applies`` is False on a single-tenant server
or without the Pro+ backup engine that can do it, so the page shows
nothing.

``PUT /backups/tenant-key`` -- set the key (PUBLIC half only; a secret key
is refused).  Needs ``lost_key_understood``: a lost key means backups nobody
can read.  New repositories use it; repositories on the previous one move
to it for their new snapshots.

``DELETE /backups/tenant-key`` -- stop using it for new repositories.

``PUT`` / ``DELETE /backups/tenant-key/escrow`` -- keep or drop the sealed
escrow copy: the tenant's secret key, encrypted on its own machine to the
operator's escrow key; the server checks the outside and cannot open it.

All but GET need Manage Backups; every change is audited, and a key change
is mailed to the tenant's backup managers.
"""

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api import backups_key_host
from backend.api.backups import _audit, _require
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.licensing.migration_compat import missing_engine_detail
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import backup_sealed_copy
from backend.services import backup_tenant_key as tenant_key
from backend.services.audit_service import EntityType

router = APIRouter(dependencies=[Depends(JWTBearer())])


class TenantKeyBody(BaseModel):
    public_key: str = Field(min_length=1, max_length=tenant_key.MAX_KEY_BYTES)
    lost_key_understood: bool = False


class SealedCopyBody(BaseModel):
    sealed_key: str = Field(
        min_length=1, max_length=backup_sealed_copy.MAX_SEALED_BYTES
    )


def _refused(refused: tenant_key.TenantKeyRefused) -> HTTPException:
    if refused.status == 402:
        return HTTPException(
            status_code=402,
            detail=missing_engine_detail("backup_engine", str(refused)),
        )
    return HTTPException(status_code=refused.status, detail=str(refused))


def _require_applies() -> None:
    if not tenant_key.applies():
        raise _refused(
            tenant_key.TenantKeyRefused(
                tenant_key.not_available_text(),
                402 if tenant_key.multitenant() else 404,
            )
        )


@router.get("/backups/tenant-key")
def tenant_key_status(db: Session = Depends(get_tenant_db)) -> Dict[str, Any]:
    return tenant_key.status(db)


@router.put("/backups/tenant-key")
def save_tenant_key(
    body: TenantKeyBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    try:
        row, moved = tenant_key.save_key(
            db, body.public_key, current_user.userid, body.lost_key_understood
        )
    except tenant_key.TenantKeyRefused as refused:
        raise _refused(refused) from refused
    _audit(
        db, current_user, EntityType.BACKUP, row.id, row.uid,
        "Backup tenant key saved",
        {"fingerprint": row.fingerprint, "kind": row.key_kind, "moved_hosts": moved,
         "lost_key_understood": True},
    )  # fmt: skip
    db.commit()
    tenant_key.notify(db, current_user.userid, row.fingerprint)
    return tenant_key.status(db)


@router.delete("/backups/tenant-key")
def retire_tenant_key(
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    _require_applies()
    row = tenant_key.retire_key(db, current_user.userid)
    if row is None:
        raise HTTPException(status_code=404, detail=tenant_key.no_key_text())
    _audit(
        db, current_user, EntityType.BACKUP, row.id, row.uid,
        "Backup tenant key retired", {"fingerprint": row.fingerprint},
    )  # fmt: skip
    db.commit()
    tenant_key.notify(db, current_user.userid, row.fingerprint, removed=True)
    return tenant_key.status(db)


@router.put("/backups/tenant-key/escrow")
def save_sealed_copy(
    body: SealedCopyBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    _require_applies()
    try:
        row = tenant_key.save_escrow(db, body.sealed_key, current_user.userid)
    except tenant_key.TenantKeyRefused as refused:
        raise _refused(refused) from refused
    _audit(
        db, current_user, EntityType.BACKUP, row.id, row.uid,
        "Backup tenant key escrow copy saved",
        {"fingerprint": row.fingerprint, "sealed_to": row.escrow_recipient},
    )  # fmt: skip
    db.commit()
    return tenant_key.status(db)


@router.delete("/backups/tenant-key/escrow")
def remove_sealed_copy(
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    _require_applies()
    row = tenant_key.remove_escrow(db)
    if row is None:
        raise HTTPException(status_code=404, detail=tenant_key.no_key_text())
    _audit(
        db, current_user, EntityType.BACKUP, row.id, row.uid,
        "Backup tenant key escrow copy removed", {"fingerprint": row.fingerprint},
    )  # fmt: skip
    db.commit()
    return tenant_key.status(db)


# The key host and the switch in place (28.5) are served with these routes,
# under the same prefixes and tags (backups_key_host).
router.include_router(backups_key_host.router)
