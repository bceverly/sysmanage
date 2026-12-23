# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes restore approval (ROADMAP 27.2, Enterprise ``backup_ops_engine``).

``GET/PUT /backups/four-eyes`` -- the tenant's setting (off by default) and
the restore requests; ``POST /backups/restore-requests/{id}/approve``,
``.../reject`` and ``.../withdraw``.  All answer 402 without the engine.
Approving sends exactly the restore that was asked for, through the same
path as an unheld restore, after checking the host can still take it.
"""

import json
import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.backups import (
    RestoreBody,
    _audit,
    _host_or_404,
    _ready_policy,
    _require,
    _uuid_or_404,
)
from backend.api import backups_restore_flow as restore_flow
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.licensing.migration_compat import missing_engine_detail
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import backup_four_eyes as four_eyes
from backend.services import backup_jobs as jobs
from backend.services import fleet_four_eyes

# Imported for their four-eyes kinds (registered on import, 28.5).
from backend.services import fleet_rate_hold  # noqa: F401  pylint: disable=W0611
from backend.services import (  # noqa: F401  pylint: disable=W0611
    fleet_schedule_approval,
)
from backend.services import backup_reach as reach
from backend.services.audit_service import EntityType

router = APIRouter(dependencies=[Depends(JWTBearer())])


def _engine_or_402():
    eng = four_eyes.engine()
    if eng is None:
        raise HTTPException(
            status_code=402,
            detail=missing_engine_detail(
                four_eyes.ENGINE,
                _("Four-eyes approval needs the Enterprise backup operations engine"),
            ),
        )
    return eng


_REFUSALS = {
    "expired": (
        409,
        lambda: _("This restore request has expired; ask for the restore again"),
    ),
    "not_pending": (409, lambda: _("This restore request has already been decided")),
    "no_role": (403, lambda: _("Permission denied: Restore Files role required")),
    "own_request": (
        403,
        lambda: _("A restore you asked for must be approved by someone else"),
    ),
    "not_requester": (
        403,
        lambda: _("Only the person who asked for this restore can withdraw it"),
    ),
}


def _refuse(code: Optional[str], request=None) -> None:
    """Raise the refusal ``code`` in the words of the request's own kind."""
    if code:
        status, _text = _REFUSALS[code]
        kind = four_eyes.KINDS.get(four_eyes.kind_of(request)) if request else None
        text = (kind.refusals if kind else {}).get(code, _text)
        raise HTTPException(status_code=status, detail=text())


def _perform_restore(db: Session, current_user, request, host) -> Dict[str, Any]:
    """Approving a held restore: exactly the restore asked for, after
    checking the host can still take it (it may have changed since)."""
    body = RestoreBody(**json.loads(request.body))
    policy = _ready_policy(db, host)
    reach.refuse_if_blocked(db, host)
    return restore_flow.perform(
        db, current_user, host, policy, body, approved_by=current_user.userid
    )


four_eyes.register(
    four_eyes.RESTORE,
    four_eyes.Kind(
        role=SecurityRoles.RESTORE_FILES,
        perform=_perform_restore,
        refusals={code: text for code, (_status, text) in _REFUSALS.items()},
    ),
)


def _request_or_404(db: Session, request_id: str) -> models.BackupRestoreRequest:
    key = _uuid_or_404(request_id, _("Restore request not found"))
    request = db.get(models.BackupRestoreRequest, key)
    if request is None:
        raise HTTPException(status_code=404, detail=_("Restore request not found"))
    return request


class FourEyesBody(BaseModel):
    enabled: bool


class FleetFourEyesBody(BaseModel):
    enabled: bool
    hosts: int = Field(
        default=fleet_four_eyes.DEFAULT_HOSTS, ge=1, le=fleet_four_eyes.MAX_HOSTS
    )
    # The rate-based hold's window in minutes (28.5); left as it is when
    # absent (an older page sends only the two above).
    window: Optional[int] = Field(default=None, ge=1, le=fleet_four_eyes.MAX_WINDOW)


class RejectBody(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=500)


def _can_approve(current_user, view: Dict[str, Any]) -> bool:
    """May ``current_user`` approve this request: someone other than the
    person who asked for it (approving it would be refused), holding what
    approving it needs."""
    if view.get("requested_by") == current_user.userid:
        return False
    return four_eyes.holds_roles(current_user, view["kind"], view.get("roles"))


@router.get("/backups/four-eyes")
def get_four_eyes(
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    eng = _engine_or_402()
    requests = four_eyes.recent(db, eng, jobs.now())
    for view in requests:
        view["fleet"] = view["kind"] in fleet_four_eyes.FLEET_KINDS
        view["can_approve"] = _can_approve(current_user, view)
    return {
        "enabled": four_eyes.enabled(),
        "ttl_hours": eng.REQUEST_TTL_HOURS,
        "fleet": {
            **fleet_four_eyes.settings(),
            "can_edit": bool(
                current_user.has_role(SecurityRoles.EDIT_USER_SECURITY_ROLES)
            ),
        },
        "requests": requests,
    }


@router.put("/backups/four-eyes/fleet")
def put_fleet_four_eyes(
    body: FleetFourEyesBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Four-eyes for fleet-wide commands (28.5): on or off, and how many
    hosts at once go ahead without a second approver.  Turning it off
    removes a control, so it takes the security-roles role, not a backup
    one."""
    _require(current_user, SecurityRoles.EDIT_USER_SECURITY_ROLES)
    _engine_or_402()
    before = fleet_four_eyes.settings()
    fleet_four_eyes.set_settings(body.enabled, body.hosts, body.window)
    after = fleet_four_eyes.settings()
    _audit(
        db,
        current_user,
        EntityType.CONFIGURATION,
        None,
        "four-eyes",
        "Four-eyes for fleet-wide commands changed",
        {"before": before, "after": after},
    )
    db.commit()
    return after


@router.put("/backups/four-eyes")
def put_four_eyes(
    body: FourEyesBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    _engine_or_402()
    four_eyes.set_enabled(body.enabled)
    _audit(
        db,
        current_user,
        EntityType.BACKUP,
        None,
        "backups",
        "Four-eyes restore approval turned on" if body.enabled
        else "Four-eyes restore approval turned off",
        {"enabled": body.enabled},
    )  # fmt: skip
    db.commit()
    return {"enabled": four_eyes.enabled()}


@router.post("/backups/restore-requests/{request_id}/approve")
def approve_restore(
    request_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    eng = _engine_or_402()
    request = _request_or_404(db, request_id)
    now = jobs.now()
    _refuse(four_eyes.approval_refusal(eng, request, current_user, now), request)
    kind = four_eyes.KINDS.get(four_eyes.kind_of(request))
    if kind is None:
        # A kind this server cannot perform (a newer server asked for it).
        raise HTTPException(
            status_code=409,
            detail=_("This server cannot carry out this kind of request"),
        )
    # A fleet-wide command names no one host: its hosts are in its body.
    host = _host_or_404(db, str(request.host_id)) if request.host_id else None
    out = kind.perform(db, current_user, request, host)
    request.status, request.decided_by, request.decided_at = (
        "approved",
        current_user.userid,
        now,
    )
    request.run_id = uuid.UUID(out["id"]) if out.get("id") else None
    db.commit()
    four_eyes.close(request)  # carried out: what it kept elsewhere goes
    return out


def _decided_audit(db: Session, current_user, request, text: str, details) -> None:
    """The audit entry of a rejection or withdrawal, in its kind's words."""
    kind = four_eyes.KINDS.get(four_eyes.kind_of(request))
    host = db.get(models.Host, request.host_id) if request.host_id else None
    _audit(
        db,
        current_user,
        EntityType.HOST,
        request.host_id,
        host.fqdn if host else None,
        getattr(kind, text) if kind is not None else f"Request {text}",
        {"request_id": str(request.id), "kind": four_eyes.kind_of(request), **details},
    )


@router.post("/backups/restore-requests/{request_id}/reject")
def reject_restore(
    request_id: str,
    body: RejectBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    eng = _engine_or_402()
    request = _request_or_404(db, request_id)
    now = jobs.now()
    code = four_eyes.approval_refusal(eng, request, current_user, now)
    # The requester withdraws instead; anyone else with the role may reject.
    _refuse(code, request)
    request.status, request.decided_by, request.decided_at = (
        "rejected",
        current_user.userid,
        now,
    )
    request.reason = body.reason
    _decided_audit(db, current_user, request, "rejected", {"reason": body.reason})
    db.commit()
    four_eyes.close(request)
    return {"status": "rejected"}


@router.post("/backups/restore-requests/{request_id}/withdraw")
def withdraw_restore(
    request_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    eng = _engine_or_402()
    request = _request_or_404(db, request_id)
    now = jobs.now()
    _refuse(four_eyes.withdraw_refusal(eng, request, current_user, now), request)
    request.status, request.decided_by, request.decided_at = (
        "withdrawn",
        current_user.userid,
        now,
    )
    _decided_audit(db, current_user, request, "withdrawn", {})
    db.commit()
    four_eyes.close(request)
    return {"status": "withdrawn"}
