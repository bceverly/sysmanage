# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The role check every air-gap route makes (ROADMAP 28.5).

Three roles: ``VIEW_AIRGAP`` for every read, ``MANAGE_AIRGAP_COLLECTION``
for the collector side (schedules, runs, media, bundles) and
``MANAGE_AIRGAP_REPOSITORY`` for the repository side (import drive, ingest,
trusted collector keys, agent mirrors).  A route names its role in its
decorator::

    @router.get("", dependencies=[airgap_role(SecurityRoles.VIEW_AIRGAP)])

The signed-download-token routes stay as they are: the token is minted only
by a route that checks the role, and it names one bundle or run.
"""

from fastapi import Depends, HTTPException

from backend.auth.auth_bearer import require_authenticated_user
from backend.i18n import _
from backend.security.roles import SecurityRoles


def _refuse_without(user, role: SecurityRoles) -> None:
    if not user.has_role(role):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: %s role required") % role.value,
        )


def airgap_role(role: SecurityRoles):
    """A route dependency: 403 unless the signed-in user holds ``role``."""

    def check(current_user=Depends(require_authenticated_user)) -> None:
        _refuse_without(current_user, role)

    # Lets tests/api/test_airgap_roles.py find every gated route and its role.
    check.airgap_role = role
    return Depends(check)


VIEW = airgap_role(SecurityRoles.VIEW_AIRGAP)
COLLECTION = airgap_role(SecurityRoles.MANAGE_AIRGAP_COLLECTION)
REPOSITORY = airgap_role(SecurityRoles.MANAGE_AIRGAP_REPOSITORY)
