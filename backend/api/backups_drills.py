# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Automated restore drills (ROADMAP 27.2, Enterprise).

``GET /host/{id}/backups/drill`` -- the host's drill schedule, the
hypervisor hosts it may use and its recent drills; ``PUT`` sets it (Manage
Backups and Create Child Host); ``POST .../drill/run`` starts one now.
``GET /backups/drills`` -- the latest drills of every host.  402 without
the engines.  See ``backend/services/backup_drill.py``.
"""

import logging
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.backups import _audit, _host_or_404, _require
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.licensing.migration_compat import missing_engine_detail
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import backup_clone as clones
from backend.services import backup_drill as drills
from backend.services import backup_jobs as jobs
from backend.services import backup_recovery as recovery

# Registers every recovery module's steps (and so its four-eyes kinds' work).
import backend.services.backup_recovery_hooks  # noqa: F401  pylint: disable=unused-import
from backend.services.audit_service import EntityType

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(JWTBearer())])

_NETWORK = r"^(?:bridge:)?[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$"


class Probe(BaseModel):
    kind: Literal["service", "port", "file"]
    unit: Optional[str] = Field(default=None, max_length=128)
    port: Optional[int] = Field(default=None, ge=1, le=65535)
    path: Optional[str] = Field(default=None, max_length=4096)
    sha256: Optional[str] = Field(default=None, max_length=64)


class DrillBody(BaseModel):
    enabled: bool = True
    interval_days: int = Field(default=30, ge=1, le=365)
    hypervisor_host_id: str = Field(min_length=1, max_length=64)
    network: Optional[str] = Field(default=None, pattern=_NETWORK)
    probes: List[Probe] = Field(default_factory=list, max_length=20)


def _engine_or_402():
    eng = drills.engine()
    if eng is None:
        raise HTTPException(status_code=402, detail=missing_engine_detail(
            clones.OPS_ENGINE,
            _("Restore drills need the Enterprise backup operations and "
              "virtualization engines"),
        ))  # fmt: skip
    return eng


def _messages() -> Dict[str, str]:
    return {
        "bad_probe": _("Each check needs a service unit, a port, or an absolute file "
                       "path with its SHA-256"),
        "too_many": _("A drill can have at most 20 checks"),
        "no_hypervisor": _("That host cannot take a KVM virtual machine now"),
    }  # fmt: skip


@router.get("/host/{host_id}/backups/drill")
def get_drill(host_id: str, db: Session = Depends(get_tenant_db)) -> Dict[str, Any]:
    _engine_or_402()
    host = _host_or_404(db, host_id)
    return {
        "drill": drills.policy_view(drills.policy_of(db, host.id)),
        "hypervisors": [
            {"id": str(h.id), "fqdn": h.fqdn} for h in clones.hypervisors(db)
        ],
        "drills": recovery.recent(db, host.id, recovery.DRILL, limit=10),
    }


@router.put("/host/{host_id}/backups/drill")
def put_drill(
    host_id: str,
    body: DrillBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    _require(current_user, SecurityRoles.CREATE_CHILD_HOST)
    eng = _engine_or_402()
    host = _host_or_404(db, host_id)
    probes = [p.model_dump(exclude_none=True) for p in body.probes]
    try:
        row = drills.save_policy(
            db, eng, host, current_user.userid, enabled=body.enabled,
            interval_days=body.interval_days, hypervisor_host_id=body.hypervisor_host_id,
            network=body.network, probes=probes,
        )  # fmt: skip
    except ValueError as error:
        # The service refuses with a code; any other ValueError's text is
        # not ours to show (logged instead).
        message = _messages().get(str(error))
        if message is None:
            logger.warning("Restore drill for host %s not saved: %s", host.id, error)
            message = _("The restore drill schedule could not be saved")
        raise HTTPException(status_code=409, detail=message) from error
    _audit(db, current_user, EntityType.HOST, host.id, host.fqdn,
           "Restore drill schedule saved", drills.policy_view(row))  # fmt: skip
    db.commit()
    return {"drill": drills.policy_view(row)}


@router.post("/host/{host_id}/backups/drill/run")
def run_drill(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    _require(current_user, SecurityRoles.CREATE_CHILD_HOST)
    eng = _engine_or_402()
    host = _host_or_404(db, host_id)
    row = drills.policy_of(db, host.id)
    if row is None:
        raise HTTPException(status_code=409, detail=_("Set up this host's drill first"))
    if drills._live_drill(db, host.id):  # pylint: disable=protected-access
        raise HTTPException(
            status_code=409, detail=_("A drill of this host is running")
        )
    if drills.hypervisor_busy(db, row.hypervisor_host_id):
        # One drill per hypervisor: a second copy beside the first could
        # starve it (two started at once on autoupd-lab, 2026-12-03).
        raise HTTPException(
            status_code=409,
            detail=_("Another drill is running on this host's hypervisor; "
                     "start this one when it finishes"),
        )  # fmt: skip
    rec = drills.start(db, eng, row, jobs.now(), actor=current_user.userid)
    _audit(db, current_user, EntityType.HOST, host.id, host.fqdn,
           "Restore drill started", {"recovery_id": str(rec.id) if rec else None})  # fmt: skip
    db.commit()
    return recovery.view(db, rec) if rec is not None else {}


@router.get("/backups/drills")
def list_drills(db: Session = Depends(get_tenant_db)) -> Dict[str, Any]:
    _engine_or_402()
    return {"drills": recovery.recent(db, None, recovery.DRILL, limit=100)}
