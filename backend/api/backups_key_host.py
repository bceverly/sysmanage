# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The tenant's key host, and moving a repository onto the tenant's key in
place (ROADMAP 28.5, MULTITENANT_SAAS).

``PUT /backups/tenant-key/key-host`` -- make one of the tenant's hosts its
key host (``host_id``) and ask its agent what it holds; the secret key is
installed there by the tenant, as root, never through SysManage.

``DELETE /backups/tenant-key/key-host`` -- no key host: reads of
repositories on the tenant's key refuse again (restore by hand).

``POST /backups/tenant-key/key-host/check`` -- ask the key host again.

``POST /host/{id}/backup-key-host-drill`` -- a restore drill of the host's
newest snapshot on the key host (a full restore that writes nothing).

``POST /host/{id}/backup-tenant-switch`` -- with ``confirm``: the host's
repository takes the tenant's key in place; its older files then move by
the rekey (the host's Encryption panel).

Each answers with the tenant key card's status (the drill with its run).
All need Manage Backups and are audited.
"""

from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.backups import _audit, _host_or_404, _policy_of, _require
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import backup_jobs as jobs
from backend.services import backup_key_host as key_host
from backend.services import backup_key_host_ops as ops
from backend.services import backup_tenant_key as tenant_key
from backend.services import backup_tenant_rewrap as rewrap
from backend.services import backup_tenant_switch as tenant_switch
from backend.services import backup_views as views
from backend.services.audit_service import EntityType

router = APIRouter(dependencies=[Depends(JWTBearer())])


class KeyHostBody(BaseModel):
    host_id: str = Field(min_length=1, max_length=64)


class SwitchBody(BaseModel):
    confirm: bool = False


def _http(refused: key_host.KeyHostRefused) -> HTTPException:
    return HTTPException(status_code=refused.status, detail=refused.detail)


def _switch_text(code: str) -> str:
    texts = {
        "no_key": tenant_key.no_key_text,
        "key_not_post_quantum": lambda: _(
            "restate moves a repository onto post-quantum keys only: set a "
            "post-quantum backup key to switch in place"
        ),
        "not_encrypted": lambda: _(
            "This repository is not on keys SysManage holds; it moves to a new "
            "repository on your key instead"
        ),
        "restate_too_old_for_rewrap": lambda: _(
            "This repository's files are sealed to a post-quantum key: moving "
            "them onto yours in place needs restate %(version)s or later on "
            "this host and restate and restate-proxy %(version)s or later on "
            "its storage host"
        )
        % {"version": rewrap.RESTATE_REWRAP_VERSION},
        "engine_too_old_for_rewrap": lambda: _(
            "This repository's files are sealed to a post-quantum key: moving "
            "them onto yours in place needs a newer Professional+ backup engine"
        ),
        "undo_journal_pending": lambda: _(
            "An earlier move of this repository still keeps its undo journal: "
            "finish that move and delete its undo journal first"
        ),
        "moving": lambda: _("Wait until the move of this host's backups is done"),
        "key_host": lambda: _(
            "Set up a key host first: only it can read the repository back "
            "with your key before the old keys go"
        ),
        "already": lambda: _("This host's backups are on your key already"),
    }
    found = texts.get(code)
    if found is not None:
        return found()
    return _("This host's backups cannot be switched to your key in place now")


@router.put("/backups/tenant-key/key-host")
def set_key_host(
    body: KeyHostBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    host = _host_or_404(db, body.host_id)
    try:
        row = key_host.set_host(db, host, current_user.userid)
    except key_host.KeyHostRefused as refused:
        raise _http(refused) from refused
    _audit(db, current_user, EntityType.HOST, host.id, host.fqdn,
           "Backup key host set", {"key_host_id": str(row.host_id)})  # fmt: skip
    db.commit()
    return tenant_key.status(db)


@router.delete("/backups/tenant-key/key-host")
def clear_key_host(
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    host_id, fqdn = key_host.describe(db)
    if not key_host.clear(db):
        raise HTTPException(status_code=404, detail=_("No key host is set"))
    _audit(db, current_user, EntityType.BACKUP, None, "backups",
           "Backup key host removed", {"key_host_id": host_id, "key_host": fqdn})  # fmt: skip
    db.commit()
    return tenant_key.status(db)


@router.post("/backups/tenant-key/key-host/check")
def check_key_host(
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    row = key_host.current(db)
    if row is None:
        raise HTTPException(status_code=404, detail=_("No key host is set"))
    if key_host.queue_check(db, row, current_user.userid) is None:
        raise HTTPException(
            status_code=409,
            detail=_("No host's backups are on your key yet, so there is nothing "
                     "to check the key host against"),
        )  # fmt: skip
    host_id, fqdn = key_host.describe(db)
    _audit(db, current_user, EntityType.BACKUP, None, "backups",
           "Backup key host check requested", {"key_host_id": host_id,
                                               "key_host": fqdn})  # fmt: skip
    db.commit()
    return tenant_key.status(db)


def _policy_or_404(db: Session, host: models.Host) -> models.BackupPolicy:
    policy = _policy_of(db, host)
    if policy is None:
        raise HTTPException(status_code=404, detail=_("This host has no backup policy"))
    return policy


@router.post("/host/{host_id}/backup-key-host-drill")
def key_host_drill(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """A restore drill of the host's newest snapshot on the key host."""
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    host = _host_or_404(db, host_id)
    policy = _policy_or_404(db, host)
    if not key_host.routes(policy, jobs.CURRENT):
        raise HTTPException(
            status_code=409,
            detail=_("This host's backups are not on your organization's own key"),
        )
    try:
        run = ops.drill(db, policy, current_user.userid)
    except key_host.KeyHostRefused as refused:
        raise _http(refused) from refused
    _audit(db, current_user, EntityType.HOST, host.id, host.fqdn,
           "Backup restore drill on the key host requested",
           {"run_id": str(run.id), "key_host_id": str(run.host_id),
            "snapshot": run.snapshot or ""})  # fmt: skip
    db.commit()
    return views.run_dict(run)


@router.post("/host/{host_id}/backup-tenant-switch")
def tenant_switch_in_place(
    host_id: str,
    body: SwitchBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """The host's repository takes the tenant's key in place (confirmed);
    the rekey then moves its older files."""
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    host = _host_or_404(db, host_id)
    policy = _policy_or_404(db, host)
    if not body.confirm:
        raise HTTPException(
            status_code=409, detail=_("Confirm the switch to your organization's key")
        )
    try:
        tenant_switch.switch(db, policy, current_user.userid)
    except tenant_switch.SwitchRefused as refused:
        raise HTTPException(
            status_code=409, detail=_switch_text(refused.code)
        ) from refused
    key = tenant_key.current(db)
    _audit(db, current_user, EntityType.HOST, host.id, host.fqdn,
           "Backup repository switched to the tenant key in place",
           {"policy_id": str(policy.id),
            "fingerprint": key.fingerprint if key else None})  # fmt: skip
    db.commit()
    return tenant_key.status(db)
