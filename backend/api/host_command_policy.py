# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Commands a host refused by its own command policy (ROADMAP 28.3).

Read-only: the host page asks which commands the host turned away in the
last days (see ``backend/services/command_policy_refusals.py``), so an action
that never ran is shown as refused by the host's policy instead of looking
like a dead button or a generic failure.  The policy itself lives on the
host, in the agent's root-owned configuration; nothing here can change it.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.persistence.models import Host
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import command_policy_refusals

router = APIRouter()


def _require_view_host(current_user) -> None:
    """An administrator, or anyone holding View Host Details."""
    if getattr(current_user, "is_admin", False):
        return
    has_role = getattr(current_user, "has_role", None)
    if callable(has_role) and has_role(SecurityRoles.VIEW_HOST_DETAILS):
        return
    raise HTTPException(
        status_code=403,
        detail=_("Permission denied: View Host Details role required"),
    )


@router.get(
    "/host/{host_id}/refused-commands",
    dependencies=[Depends(JWTBearer())],
)
def host_refused_commands(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """The host's commands refused by its command policy, newest first."""
    _require_view_host(current_user)
    try:
        host_uuid = uuid.UUID(host_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=_("Invalid host ID format")
        ) from exc
    if db.query(Host.id).filter(Host.id == host_uuid).first() is None:
        raise HTTPException(status_code=404, detail=_("Host not found"))
    return {
        "window_days": command_policy_refusals.WINDOW_DAYS,
        "refusals": command_policy_refusals.recent_refusals(db, str(host_uuid)),
    }
