# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Verify the audit log's hash chain (ROADMAP 28.5).

``GET /api/v1/audit-log/chain/verify`` walks the chain of the database the
caller is working in (the server's, or the active tenant's) and reports
edited rows, missing rows and broken links (backend/services/audit_chain.py).
Read-only; needs View Audit Log.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from backend.api.role_required import role_required
from backend.auth.auth_bearer import JWTBearer
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import audit_chain

router = APIRouter(prefix="/audit-log", tags=["audit-log"])


@router.get(
    "/chain/verify",
    dependencies=[
        Depends(JWTBearer()),
        role_required(SecurityRoles.VIEW_AUDIT_LOG),
    ],
)
def verify_audit_chain(db_session: Session = Depends(get_tenant_db)) -> dict:
    """The chain's verification report for the caller's database."""
    return audit_chain.verify_chain(db_session)
