# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backups of hosts that are gone (ROADMAP 28.24, every edition).

``GET /backups/gone`` -- repositories left by deleted hosts (or deleted
policies), long-silent hosts with backups, repositories a scan found that
nothing owns, each with its off-site status and the removals it allows;
``PUT /backups/gone/settings`` -- the silence threshold, the safe-removal
rule and how far ahead a gone host's cloud copy expiring is warned about; ``POST /backups/gone/{id}/remove`` and
``POST /backups/gone/silent/{host_id}/remove`` -- a safe removal (ordinary
confirmation, only behind a complete, verified off-site copy) or a removal
anyway (the host's name typed; four-eyes approval where licensed and on);
``POST /backups/targets/{id}/repository-scan`` -- list the storage's
repositories; ``POST /backups/gone/{id}/holds/{hold_id}/release`` -- a
legal hold that outlived its host (Enterprise, as every release is).
"""

import json
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api import backups_legal_hold as legal_hold
from backend.api.backups import _audit, _host_or_404, _policy_of, _require, _uuid_or_404
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import backup_four_eyes as four_eyes
from backend.services import backup_gone as gone
from backend.services import backup_gone_offsite as cover
from backend.services import backup_gone_removal as removal
from backend.services import backup_gone_runs as runs
from backend.services import backup_gone_views as views
from backend.services import backup_jobs as jobs
from backend.services.audit_service import EntityType

router = APIRouter(dependencies=[Depends(JWTBearer())])

_REFUSALS = {
    "busy": (409, lambda: _("A removal of these backups is already under way")),
    "reclaimed": (
        409,
        lambda: _("A host backs up into this repository again; it is not left behind"),
    ),
    "held": (
        409,
        lambda: _("A legal hold covers these backups; release it before removing them"),
    ),
    "no_storage_host": (
        409,
        lambda: _("The storage host of these backups is not known to SysManage"),
    ),
    "needs_agent": (
        409,
        lambda: _(
            "The storage host cannot remove a whole repository yet: it needs a "
            "newer restate and SysManage agent"
        ),
    ),
    "not_covered": (
        409,
        lambda: _(
            "Not every snapshot has a complete, verified off-site copy; only a "
            "removal anyway is possible"
        ),
    ),
    "name_mismatch": (422, lambda: _("Type the host's name exactly to confirm")),
    "not_silent": (
        409,
        lambda: _("This host has been seen recently; its backups are not left behind"),
    ),
    "nothing": (404, lambda: _("No backups to remove")),
}


def _refuse(code: Optional[str]) -> None:
    if code:
        status, text = _REFUSALS[code]
        raise HTTPException(status_code=status, detail=text())


class SettingsBody(BaseModel):
    threshold_days: int = Field(ge=gone.MIN_DAYS, le=gone.MAX_DAYS)
    safe_rule: Literal["all", "newest"]
    # Days ahead of a gone host's cloud copy expiring that managers are told.
    expiry_days: Optional[int] = Field(default=None, ge=gone.MIN_DAYS, le=gone.MAX_DAYS)


class RemoveBody(BaseModel):
    mode: Literal["safe", "anyway"]
    confirm_name: Optional[str] = Field(default=None, max_length=255)


def _row_or_404(db: Session, gone_id: str) -> models.BackupGoneRepository:
    key = _uuid_or_404(gone_id, _("Backup repository not found"))
    row = db.get(models.BackupGoneRepository, key)
    if row is None:
        raise HTTPException(status_code=404, detail=_("Backup repository not found"))
    return row


@router.get("/backups/gone")
def list_gone(db: Session = Depends(get_tenant_db)) -> Dict[str, Any]:
    out = views.overview(db)
    db.commit()  # requests settled since the last look
    return out


@router.put("/backups/gone/settings")
def put_gone_settings(
    body: SettingsBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    gone.save_settings(body.threshold_days, body.safe_rule, body.expiry_days)
    saved = {"threshold_days": body.threshold_days, "safe_rule": body.safe_rule,
             "expiry_days": body.expiry_days or gone.expiry_days()}  # fmt: skip
    _audit(
        db, current_user, EntityType.BACKUP, None, "backups",
        "Gone-host backup settings changed", saved,
    )  # fmt: skip
    db.commit()
    return saved


def _audit_request(db: Session, user, rows, mode: str) -> None:
    first = rows[0]
    _audit(
        db, user, EntityType.BACKUP, first.host_id, removal.expected_name(first),
        "Removal of a gone host's backups requested (behind a verified off-site copy)"
        if mode == removal.SAFE
        else "Removal anyway of a gone host's backups requested: the only copy",
        {"mode": mode, "repositories": [r.repository_path for r in rows],
         "offsite": [json.loads(cover.summary_json(removal.coverage_of(db, r)))
                     for r in rows]},
    )  # fmt: skip


def _remove(db: Session, user, rows, body: RemoveBody) -> Dict[str, Any]:
    if removal.needs_approval(body.mode):
        _audit_request(db, user, rows, body.mode)
        return removal.hold(db, user, rows, body.mode)  # commits
    out = removal.start(db, user, rows, body.mode)
    _audit_request(db, user, rows, body.mode)
    db.commit()
    return out


@router.post("/backups/gone/{gone_id}/remove")
def remove_gone(
    gone_id: str,
    body: RemoveBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    row = _row_or_404(db, gone_id)
    _refuse(removal.refusal(db, [row], body.mode, body.confirm_name))
    return _remove(db, current_user, [row], body)


@router.post("/backups/gone/silent/{host_id}/remove")
def remove_silent(
    host_id: str,
    body: RemoveBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """A long-silent host's backups: recorded first, then removed the same
    way; nothing is recorded or changed when the removal is refused."""
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    host = _host_or_404(db, host_id)
    policy = _policy_of(db, host)
    if policy is None:
        _refuse("nothing")
    _refuse(removal.silent_refusal(db, policy, host))
    nested = db.begin_nested()
    rows = gone.retain_policy(db, policy, host, gone.SILENT, current_user.userid)
    code = removal.refusal(db, rows, body.mode, body.confirm_name)
    if code:
        nested.rollback()
        _refuse(code)
    nested.commit()
    return _remove(db, current_user, rows, body)


@router.post("/backups/targets/{target_id}/repository-scan")
def scan_target(
    target_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    key = _uuid_or_404(target_id, _("Backup target not found"))
    target = db.get(models.BackupTarget, key)
    if target is None:
        raise HTTPException(status_code=404, detail=_("Backup target not found"))
    scan = runs.queue_scan(db, target, current_user.userid)
    if scan is None:
        raise HTTPException(
            status_code=409,
            detail=_(
                "The storage host cannot list its repositories yet: it needs a "
                "newer restate and SysManage agent"
            ),
        )
    _audit(
        db, current_user, EntityType.BACKUP, target.id, target.name,
        "Storage scanned for backups of hosts that are gone", {"scan_id": str(scan.id)},
    )  # fmt: skip
    db.commit()
    return {"id": str(scan.id), "status": scan.status}


@router.post("/backups/gone/{gone_id}/holds/{hold_id}/release")
def release_gone_hold(
    gone_id: str,
    hold_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """A legal hold that outlived its host is released like any other
    (Enterprise backup_ops_engine)."""
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    eng = legal_hold._engine_or_402()  # pylint: disable=protected-access
    row = _row_or_404(db, gone_id)
    holds = json.loads(row.holds or "[]")
    hold = next((h for h in holds if h.get("id") == hold_id), None)
    if hold is None:
        raise HTTPException(status_code=404, detail=_("Legal hold not found"))
    legal_hold._refuse(  # pylint: disable=protected-access
        eng.release_refusal({"released_at": hold.get("released_at")})
    )
    hold["released_by"] = current_user.userid
    hold["released_at"] = jobs.now().isoformat()
    row.holds, row.updated_at = json.dumps(holds), jobs.now()
    _audit(
        db, current_user, EntityType.BACKUP, row.host_id, row.fqdn or row.repo_dir,
        "Backup snapshot released from legal hold",
        {"hold_id": hold_id, "snapshot": hold.get("snapshot"), "owner": hold.get("owner")},
    )  # fmt: skip
    db.commit()
    return hold


def _perform_approved(db: Session, current_user, request, _host) -> Dict[str, Any]:
    """Four-eyes approved a removal anyway: send it."""
    rows = removal.approved_rows(db, request)
    if not rows:
        raise HTTPException(
            status_code=409, detail=_("This removal is no longer waiting")
        )
    if any(gone.active_holds(r) for r in rows):
        _refuse("held")
    body = json.loads(request.body)
    out = removal.start(
        db, current_user, rows, body.get("mode") or removal.ANYWAY,
        approved_by=current_user.userid,
    )  # fmt: skip
    _audit(
        db, current_user, EntityType.BACKUP, rows[0].host_id,
        removal.expected_name(rows[0]),
        "Removal anyway of a gone host's backups approved",
        {"request_id": str(request.id), "requested_by": request.requested_by,
         "repositories": [r.repository_path for r in rows]},
    )  # fmt: skip
    if not rows[0].removal_run_id:
        out["id"] = str(rows[0].id)
    return out


four_eyes.register(
    removal.KIND,
    four_eyes.Kind(
        role=SecurityRoles.MANAGE_BACKUPS,
        perform=_perform_approved,
        refusals={
            "own_request": lambda: _(
                "A removal you asked for must be approved by someone else"
            ),
            "expired": lambda: _("This removal request has expired; ask for it again"),
            "no_role": lambda: _("Permission denied: %s role required")
            % SecurityRoles.MANAGE_BACKUPS.value,
        },
    ),
)
