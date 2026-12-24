# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Only a holder of Manage Tenants can grant or remove it (ROADMAP 28.5).

Security roles are server-wide, and Manage Tenants makes its holder a
platform operator on a multi-tenant server.  Edit User Security Roles alone
used to be enough to hand it to anyone, the caller included.  Every path that
writes security roles now asks this module first:

* ``PUT /security-roles/user/{id}`` (``backend/api/security_roles.py``):
  adding it to, or removing it from, any user.
* ``POST /invitations`` (``backend/api/invitations.py``): an invitation that
  carries it (the roles are assigned when the invitation is accepted).
* Identity-provider group mappings (``backend/api/external_idp.py``):
  creating or deleting a mapping whose role is Manage Tenants.  A mapping
  keeps no record of who created it, so one that already exists still
  applies at sign-in; from 2026-12-24 only a holder can create one, and every
  sign-in that grants the role through a mapping is written to the audit log
  (:func:`audit_sign_in_grant`).

The first-administrator bootstrap (``backend/api/first_admin.py``) grants
every role to the first administrator; it only runs while no administrator
exists, so it is not gated here.
"""

import logging
from typing import Iterable, Mapping, Optional

from fastapi import HTTPException

from backend.i18n import _
from backend.persistence import models
from backend.security.roles import SecurityRoles, check_user_has_role
from backend.services.audit_service import ActionType, AuditService, EntityType

logger = logging.getLogger(__name__)

MANAGE_TENANTS = SecurityRoles.MANAGE_TENANTS


def refusal() -> HTTPException:
    """The 403 every path answers a caller without the role."""
    return HTTPException(
        status_code=403,
        detail=_(
            "Only a user who holds the Manage Tenants role can grant or remove it."
        ),
    )


def is_manage_tenants(role_name: Optional[str]) -> bool:
    """Whether ``role_name`` names Manage Tenants (case and spacing ignored,
    so a near-miss spelling cannot slip a mapping past the check)."""
    return " ".join((role_name or "").split()).casefold() == (
        MANAGE_TENANTS.value.casefold()
    )


def _role_id(db) -> Optional[str]:
    row = db.query(models.SecurityRole.id).filter(
        models.SecurityRole.name == MANAGE_TENANTS.value
    )
    found = row.first()
    return str(found[0]) if found else None


def refuse_change(db, caller_id, before: Iterable, after: Iterable) -> None:
    """403 when the role set moving from ``before`` to ``after`` (role ids)
    adds or removes Manage Tenants and the caller does not hold it."""
    role_id = _role_id(db)
    if role_id is None:
        return
    had = role_id in {str(r) for r in before}
    has = role_id in {str(r) for r in after}
    if had != has and not check_user_has_role(db, caller_id, MANAGE_TENANTS):
        raise refusal()


def refuse_mapping(caller, role_name: Optional[str]) -> None:
    """403 when an identity-provider mapping for ``role_name`` would grant
    Manage Tenants and ``caller`` (a signed-in user) does not hold it."""
    if is_manage_tenants(role_name) and not caller.has_role(MANAGE_TENANTS):
        raise refusal()


def audit_sign_in_grant(db, user, role_ids: Mapping, already_held, provider_id):
    """Write an audit entry when a sign-in's group mappings grant Manage
    Tenants to ``user`` who did not hold it (``role_ids`` maps the granted
    role names to ids, ``already_held`` is the ids the user had)."""
    role_id = role_ids.get(MANAGE_TENANTS.value)
    if role_id is None or role_id in already_held:
        return
    logger.warning(
        "Identity provider %s granted Manage Tenants to %s at sign-in",
        provider_id,
        user.id,
    )
    AuditService.log(
        db=db,
        action_type=ActionType.PERMISSION_CHANGE,
        entity_type=EntityType.USER,
        description=(
            f"Manage Tenants granted to {user.userid} at sign-in by an "
            "identity provider group mapping"
        ),
        user_id=user.id,
        username=user.userid,
        entity_id=str(user.id),
        entity_name=user.userid,
        details={"role": MANAGE_TENANTS.value, "provider_id": str(provider_id)},
        commit=False,
    )
