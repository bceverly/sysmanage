# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Fresh compliance evidence for Run scan.

``POST /host/{id}/compliance-evidence/refresh`` -- ask the host's agent for
its evidence now; the answer says whether it was asked and since when.
``GET /host/{id}/compliance-evidence`` -- when the stored evidence was
collected and received, for the caller waiting on the refresh.

Run scan (the compliance pages) calls the first, waits until the second
shows evidence received after the request (or ``wait_seconds`` pass), then
runs the scan -- so a setting fixed a minute ago is judged as fixed.
"""

import uuid
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.services import compliance_evidence_refresh as refresh

router = APIRouter(dependencies=[Depends(JWTBearer())])


def _host_or_404(db: Session, host_id: str) -> models.Host:
    try:
        key = uuid.UUID(host_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail={"code": "host_not_found"}) from exc
    host = db.get(models.Host, key)
    if host is None or host.approval_status != "approved":
        raise HTTPException(status_code=404, detail={"code": "host_not_found"})
    return host


@router.post("/host/{host_id}/compliance-evidence/refresh")
def refresh_evidence(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    _current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Ask the host for its compliance evidence now."""
    answer = refresh.request(db, _host_or_404(db, host_id))
    db.commit()
    return answer


@router.get("/host/{host_id}/compliance-evidence")
def evidence_status(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    _current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """When the host's stored evidence was collected and received."""
    return refresh.status(db, _host_or_404(db, host_id))
