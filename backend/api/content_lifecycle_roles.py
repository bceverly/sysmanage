# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The role check every content lifecycle route makes (ROADMAP 28.5).

Two roles: ``VIEW_CONTENT_LIFECYCLE`` for every read (environments, content
views, versions, diffs, bindings, the audit trail, site subscriptions) and
``MANAGE_CONTENT_LIFECYCLE`` for every change to them (create, edit, delete,
reorder; subscribe a site).  A route names its role in its decorator::

    @router.get("...", dependencies=[Depends(JWTBearer()), clm_roles.VIEW])

Publish, promote, rollback and the serving routes keep the package roles
they check in their bodies (Apply Software Update, Add Package, Add
Third-Party Repository): they run a plan on a host.  The content-view media
export is an air-gap route (backend/api/airgap_roles.py).
"""

from fastapi import Depends, HTTPException

from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.security.roles import SecurityRoles


def content_lifecycle_role(role: SecurityRoles):
    """A route dependency: 403 unless the signed-in user holds ``role``."""

    def check(current_user=Depends(require_authenticated_user)) -> None:
        if not current_user.has_role(role):
            raise HTTPException(
                status_code=403,
                detail=_("Permission denied: %s role required") % role.value,
            )

    # Lets tests/api/test_content_lifecycle_roles.py find every gated route.
    check.content_lifecycle_role = role
    return Depends(check)


VIEW = content_lifecycle_role(SecurityRoles.VIEW_CONTENT_LIFECYCLE)
MANAGE = content_lifecycle_role(SecurityRoles.MANAGE_CONTENT_LIFECYCLE)

# A route's whole dependency list: a login and its role.
READ = [Depends(JWTBearer()), VIEW]
WRITE = [Depends(JWTBearer()), MANAGE]
