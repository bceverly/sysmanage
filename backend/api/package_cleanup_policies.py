# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Fleet cleanup policies (ROADMAP 27.8 S5, Pro+).

  GET    /cleanup-policies                       the policies
  POST   /cleanup-policies                       a new one
  PUT    /cleanup-policies/{id}                  change one
  DELETE /cleanup-policies/{id}                  remove one (its open rollout ends)
  POST   /cleanup-policies/{id}/run              fire it now
  GET    /cleanup-policies/rollouts              rollouts, newest first, with
                                                 every host of every started fleet
  POST   /cleanup-policies/rollouts/{id}/resume  past a halted fleet (reason)
  POST   /cleanup-policies/rollouts/{id}/cancel  no further fleet (reason)
  GET    /cleanup-policies/report                reclaimable space per host and
                                                 in total (optionally one policy's)

The rules are the ``automation_engine``'s (402 without it, or with one that
predates cleanup policies).  Reading needs a signed-in user; changing,
firing, resuming and canceling need Remove Package -- the role a manual
cleanup's apply needs -- and are audited.  Settings the engine refuses come
back 422 with ``{"code"}`` for the UI to explain.
"""

import uuid
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.upgrade_profiles import _check_automation_module, _parse_uuid_or_400
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import package_cleanup_policy as policies
from backend.services.audit_service import ActionType, AuditService, EntityType

router = APIRouter(tags=["packages"], dependencies=[Depends(JWTBearer())])


class StageRequest(BaseModel):
    name: str = Field("", max_length=120)
    tag_id: str = Field(..., min_length=1, max_length=64)
    soak_hours: float = Field(0, ge=0, le=720)


class PolicyRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    enabled: bool = True
    tag_id: Optional[str] = Field(None, max_length=64)
    cron: str = Field(..., min_length=1, max_length=100)
    mode: str = Field("apply", max_length=8)
    keep_kernels: int = 2
    remove_orphans: bool = True
    clean_caches: bool = False
    never_remove: List[str] = Field(default_factory=list, max_length=200)
    rollout_enabled: bool = False
    rollout_max_failure_pct: int = 0
    rollout_stages: List[StageRequest] = Field(default_factory=list, max_length=20)


class ReasonRequest(BaseModel):
    reason: str = Field(..., min_length=1, max_length=1000)


def _engine():
    eng = _check_automation_module()
    if not policies.aligned(eng):
        raise HTTPException(
            status_code=402,
            detail=_("Cleanup policies need a newer SysManage Professional+ engine"),
        )
    return eng


def _require_role(user) -> None:
    if not user.has_role(SecurityRoles.REMOVE_PACKAGE):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: %s role required")
            % SecurityRoles.REMOVE_PACKAGE.value,
        )


def _tag_or_422(db, tag_id: Optional[str]) -> Optional[uuid.UUID]:
    if not tag_id:
        return None
    key = _parse_uuid_or_400(tag_id, "tag_id")
    if db.get(models.Tag, key) is None:
        raise HTTPException(status_code=422, detail={"code": "unknown_tag"})
    return key


def _validated(eng, db, body: PolicyRequest) -> dict:
    """The engine's normalized settings, or 422 with its code."""
    stages = []
    if body.rollout_enabled:
        for stage in body.rollout_stages:
            _tag_or_422(db, stage.tag_id)
            stages.append({"name": stage.name, "tag_id": stage.tag_id,
                           "soak_minutes": int(round(stage.soak_hours * 60))})  # fmt: skip
    try:
        return eng.cleanup_policy_validate({
            "name": body.name, "mode": body.mode, "keep_kernels": body.keep_kernels,
            "remove_orphans": body.remove_orphans, "clean_caches": body.clean_caches,
            "never_remove": body.never_remove, "cron": body.cron, "stages": stages,
            "max_failure_pct": body.rollout_max_failure_pct,
        })  # fmt: skip
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": str(exc)}) from exc


def _view(row: models.PackageCleanupPolicy) -> dict:
    out = row.to_dict()
    out["rollout_enabled"] = bool(row.stages)
    out["rollout_max_failure_pct"] = out["max_failure_pct"]
    out["rollout_stages"] = [
        {"name": s.get("name") or "", "tag_id": s.get("tag_id"),
         "soak_hours": round((s.get("soak_minutes") or 0) / 60.0, 2)}
        for s in row.stages or []
    ]  # fmt: skip
    return out


def _audit(db, user, row, description: str, details=None) -> None:
    AuditService.log(
        db=db, action_type=ActionType.UPDATE, entity_type=EntityType.UPDATE_POLICY,
        entity_id=str(row.id), entity_name=row.name, description=description,
        user_id=user.id, username=user.userid, details=details, commit=False,
    )  # fmt: skip


def _policy_or_404(db, policy_id: str) -> models.PackageCleanupPolicy:
    row = db.get(
        models.PackageCleanupPolicy, _parse_uuid_or_400(policy_id, "policy_id")
    )
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "policy_not_found"})
    return row


def _store(eng, row, settings: dict, body: PolicyRequest, tag, now) -> None:
    row.name, row.enabled, row.tag_id = settings["name"], body.enabled, tag
    row.cron, row.mode = settings["cron"], settings["mode"]
    row.keep_kernels = settings["keep_kernels"]
    row.remove_orphans = settings["remove_orphans"]
    row.clean_caches = settings["clean_caches"]
    row.never_remove = settings["never_remove"]
    row.stages = settings["stages"]
    row.max_failure_pct = settings["max_failure_pct"]
    row.next_run = policies.next_run(eng, row.cron, now) if body.enabled else None
    row.updated_at = now


@router.get("")
def list_policies(
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),  # pylint: disable=unused-argument
):
    _engine()
    rows = db.query(models.PackageCleanupPolicy).order_by(
        models.PackageCleanupPolicy.name
    )
    return [_view(r) for r in rows]


@router.post("")
def create_policy(
    body: PolicyRequest,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    eng = _engine()
    _require_role(current_user)
    settings = _validated(eng, db, body)
    tag = _tag_or_422(db, body.tag_id)
    now = policies.now_naive()
    row = models.PackageCleanupPolicy(id=uuid.uuid4(), created_by=current_user.userid,
                                      created_at=now)  # fmt: skip
    _store(eng, row, settings, body, tag, now)
    db.add(row)
    db.flush()
    _audit(db, current_user, row, _("Cleanup policy created"), _view(row))
    db.commit()
    return _view(row)


@router.put("/{policy_id}")
def update_policy(
    policy_id: str,
    body: PolicyRequest,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    eng = _engine()
    _require_role(current_user)
    row = _policy_or_404(db, policy_id)
    settings = _validated(eng, db, body)
    _store(eng, row, settings, body, _tag_or_422(db, body.tag_id), policies.now_naive())
    _audit(db, current_user, row, _("Cleanup policy changed"), _view(row))
    db.commit()
    return _view(row)


@router.delete("/{policy_id}")
def delete_policy(
    policy_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    _engine()
    _require_role(current_user)
    row = _policy_or_404(db, policy_id)
    now = policies.now_naive()
    rollout = policies.open_rollout(db, row.id)
    if rollout is not None:
        policies.end(db, rollout, policies.CANCELED, now, current_user.userid,
                     policies.POLICY_GONE)  # fmt: skip
    _audit(db, current_user, row, _("Cleanup policy deleted"))
    db.delete(row)
    db.commit()
    return {"deleted": True}


@router.post("/{policy_id}/run")
def run_policy(
    policy_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Fire the policy now (its schedule is unchanged)."""
    eng = _engine()
    _require_role(current_user)
    row = _policy_or_404(db, policy_id)
    rollout = policies.start(db, eng, row, policies.now_naive(), current_user.userid)
    if rollout is None:
        raise HTTPException(status_code=409, detail={"code": "rollout_open"})
    db.commit()
    return policies.view(db, rollout)


@router.get("/rollouts")
def list_rollouts(
    policy_id: Optional[str] = None,
    limit: int = Query(20, ge=1, le=200),
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),  # pylint: disable=unused-argument
):
    _engine()
    rollouts = models.PackageCleanupRollout
    query = db.query(rollouts)
    if policy_id:
        query = query.filter(
            rollouts.policy_id == _parse_uuid_or_400(policy_id, "policy_id")
        )
    return [policies.view(db, r)
            for r in query.order_by(rollouts.started_at.desc()).limit(limit)]  # fmt: skip


def _rollout_or_404(db, rollout_id: str) -> models.PackageCleanupRollout:
    row = db.get(
        models.PackageCleanupRollout, _parse_uuid_or_400(rollout_id, "rollout_id")
    )
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "rollout_not_found"})
    return row


@router.post("/rollouts/{rollout_id}/resume")
def resume_rollout(
    rollout_id: str,
    body: ReasonRequest,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    _engine()
    _require_role(current_user)
    rollout = _rollout_or_404(db, rollout_id)
    if rollout.status != policies.HALTED:
        raise HTTPException(status_code=409, detail={"code": "not_halted"})
    policies.resume(db, rollout, current_user.userid, body.reason.strip(),
                    policies.now_naive())  # fmt: skip
    db.commit()
    return policies.view(db, rollout)


@router.post("/rollouts/{rollout_id}/cancel")
def cancel_rollout(
    rollout_id: str,
    body: ReasonRequest,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    _engine()
    _require_role(current_user)
    rollout = _rollout_or_404(db, rollout_id)
    if rollout.status not in policies.OPEN:
        raise HTTPException(status_code=409, detail={"code": "rollout_ended"})
    policies.end(db, rollout, policies.CANCELED, policies.now_naive(),
                 current_user.userid, body.reason.strip())  # fmt: skip
    db.commit()
    return policies.view(db, rollout)


@router.get("/report")
def fleet_report(
    policy_id: Optional[str] = None,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),  # pylint: disable=unused-argument
):
    """Reclaimable space per host (each one's latest plan) and in total."""
    eng = _engine()
    host_ids = None
    if policy_id:
        row = _policy_or_404(db, policy_id)
        host_ids = [str(h.id) for h in policies.covered_hosts(db, row)]
    return eng.cleanup_fleet_report(policies.report_rows(db, host_ids))
