# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A route dependency that refuses a signed-in user without one role.

ROADMAP 28.5 ("Role checks on remaining shared-state routes"): routes that
change state shared by every operator (stored secrets, the vault, identity
providers, registration keys, host approval) checked only for a login.  Each
now names its role in its decorator, where the route list and the command
inventory's sender scan both see it::

    @router.post(
        "", dependencies=[Depends(JWTBearer()), role_required(SecurityRoles.ADD_SECRET)]
    )
"""

from fastapi import Depends, HTTPException

from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.security.roles import SecurityRoles


def role_required(role: SecurityRoles):
    """403 unless the signed-in user holds ``role``."""

    def check(current_user=Depends(require_authenticated_user)) -> None:
        if not current_user.has_role(role):
            raise HTTPException(
                status_code=403,
                detail=_("Permission denied: %s role required") % role.value,
            )

    # Lets tests/api/test_shared_state_route_roles.py read each route's role.
    check.required_role = role
    return Depends(check)


# backend/api/host.py sits at the 1000-line limit, so the dependency lists of
# its two routes live here: adding a host (approved on creation) needs Approve
# Host Registration; editing a host's name and addresses needs Edit Host
# Hostname.
ADD_HOST = [
    Depends(JWTBearer()),
    role_required(SecurityRoles.APPROVE_HOST_REGISTRATION),
]
EDIT_HOST = [Depends(JWTBearer()), role_required(SecurityRoles.EDIT_HOST_HOSTNAME)]

# Every repository-mirror write (mirrors, their snaps and images, platform
# configurations, mirror tools on a host, the mirror settings and the default
# mirror per platform): Manage Repository Mirrors.
MANAGE_MIRRORS_ROLE = role_required(SecurityRoles.MANAGE_REPOSITORY_MIRRORS)
MANAGE_MIRRORS = [Depends(JWTBearer()), MANAGE_MIRRORS_ROLE]

# Reading identity-provider settings (providers, their group mappings, the
# sign-in settings) needs the role that changes them, Edit User Security Roles
# (ROADMAP 28.5): they showed every user issuer URLs, client ids, bind DNs and
# group mappings.  The login page reads /api/auth/sso/providers instead.
IDP_SETTINGS_ROLE = role_required(SecurityRoles.EDIT_USER_SECURITY_ROLES)
