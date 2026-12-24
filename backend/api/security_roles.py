# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
API endpoints for managing security roles and user permissions.
"""

from typing import Any, Dict, List
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.api.error_constants import error_current_user_not_found
from backend.auth.auth_bearer import get_current_user
from backend.i18n import _
from backend.persistence.db import get_db
from backend.persistence.models import (
    SecurityRole,
    SecurityRoleGroup,
    User,
    UserSecurityRole,
)
from backend.security import manage_tenants_guard
from backend.security.roles import SecurityRoles, check_user_has_role
from backend.services.audit_service import ActionType, AuditService, EntityType

# Phase 13.2.1: the /api part of the prefix moved to registration
# (_include_versioned) so this serves /api/v1/security-roles + /api alias.
router = APIRouter(prefix="/security-roles", tags=["security-roles"])


class SecurityRoleResponse(BaseModel):
    """Response model for a security role."""

    id: UUID
    name: str
    description: str | None = None
    group_id: UUID
    group_name: str

    class Config:
        from_attributes = True


class SecurityRoleGroupResponse(BaseModel):
    """Response model for a security role group with its roles."""

    id: UUID
    name: str
    description: str | None = None
    roles: List[SecurityRoleResponse]

    class Config:
        from_attributes = True


class UserRolesRequest(BaseModel):
    """Request model for updating user security roles."""

    role_ids: List[str]  # Accept string UUIDs from frontend


class UserRolesResponse(BaseModel):
    """Response model for user security roles."""

    user_id: UUID
    role_ids: List[str]  # Return string UUIDs to frontend

    class Config:
        from_attributes = True


@router.get("/groups", response_model=List[SecurityRoleGroupResponse])
def get_all_role_groups(
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """
    Get all security role groups with their roles.
    Requires VIEW_USER_SECURITY_ROLES permission.
    """
    # Check if current user has permission to view user security roles
    current_user_obj = db.query(User).filter(User.userid == current_user).first()
    if not current_user_obj:
        raise HTTPException(status_code=401, detail=error_current_user_not_found())

    if not check_user_has_role(
        db, current_user_obj.id, SecurityRoles.VIEW_USER_SECURITY_ROLES
    ):
        raise HTTPException(
            status_code=403,
            detail=_("You do not have permission to view user security roles"),
        )

    groups = db.query(SecurityRoleGroup).order_by(SecurityRoleGroup.id).all()

    # Bulk-fetch all roles in one ordered query rather than one query
    # per group (flagged in the Phase 6 N+1 audit).
    all_roles = (
        db.query(SecurityRole).order_by(SecurityRole.group_id, SecurityRole.id).all()
    )
    roles_by_group: dict = {}
    for role in all_roles:
        roles_by_group.setdefault(role.group_id, []).append(role)

    result = []
    for group in groups:
        roles = roles_by_group.get(group.id, [])

        role_responses = [
            SecurityRoleResponse(
                id=role.id,
                name=role.name,
                description=role.description,
                group_id=role.group_id,
                group_name=group.name,
            )
            for role in roles
        ]

        result.append(
            SecurityRoleGroupResponse(
                id=group.id,
                name=group.name,
                description=group.description,
                roles=role_responses,
            )
        )

    return result


@router.get("/user/{user_id}", response_model=UserRolesResponse)
def get_user_roles(
    user_id: UUID,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """
    Get all security roles for a specific user.
    Requires VIEW_USER_SECURITY_ROLES permission.
    """
    # Check if current user has permission to view user security roles
    current_user_obj = db.query(User).filter(User.userid == current_user).first()
    if not current_user_obj:
        raise HTTPException(status_code=401, detail=error_current_user_not_found())

    if not check_user_has_role(
        db, current_user_obj.id, SecurityRoles.VIEW_USER_SECURITY_ROLES
    ):
        raise HTTPException(
            status_code=403,
            detail=_("You do not have permission to view user security roles"),
        )

    # Verify user exists
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail=_("User not found"))

    # Get user's role IDs
    user_roles: List[Any] = (
        db.query(UserSecurityRole.role_id)
        .filter(UserSecurityRole.user_id == user_id)
        .all()
    )

    role_ids = [str(role[0]) for role in user_roles]

    return UserRolesResponse(user_id=user_id, role_ids=role_ids)


@router.put("/user/{user_id}", response_model=UserRolesResponse)
def update_user_roles(
    user_id: UUID,
    request: UserRolesRequest,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """
    Update security roles for a specific user.
    Requires EDIT_USER_SECURITY_ROLES permission.
    """
    # Get current user's UUID from their userid (email)
    current_user_obj = db.query(User).filter(User.userid == current_user).first()
    if not current_user_obj:
        raise HTTPException(status_code=401, detail=error_current_user_not_found())
    current_user_uuid = current_user_obj.id

    # Check if current user has permission to edit user security roles
    if not check_user_has_role(
        db, current_user_uuid, SecurityRoles.EDIT_USER_SECURITY_ROLES
    ):
        raise HTTPException(
            status_code=403,
            detail=_("You do not have permission to edit user security roles"),
        )

    # Verify user exists
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail=_("User not found"))

    # Convert string UUIDs to UUID objects, then verify all role IDs
    # exist in a single query rather than per-id ``.first()`` (flagged
    # in the Phase 6 N+1 audit).
    role_uuids = []
    for role_id_str in request.role_ids:
        try:
            role_uuids.append(UUID(role_id_str))
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=_("Invalid UUID format: %s") % role_id_str,
            ) from exc

    if role_uuids:
        existing_role_ids = {
            row[0]
            for row in db.query(SecurityRole.id)
            .filter(SecurityRole.id.in_(role_uuids))
            .all()
        }
        for role_uuid in role_uuids:
            if role_uuid not in existing_role_ids:
                raise HTTPException(
                    status_code=400,
                    detail=_("Role with ID %s does not exist") % role_uuid,
                )

    # Only a holder of Manage Tenants may add or remove it (ROADMAP 28.5).
    before_ids: List[Any] = [
        row[0]
        for row in db.query(UserSecurityRole.role_id)
        .filter(UserSecurityRole.user_id == user_id)
        .all()
    ]
    manage_tenants_guard.refuse_change(db, current_user_uuid, before_ids, role_uuids)

    # Delete existing user roles
    db.query(UserSecurityRole).filter(UserSecurityRole.user_id == user_id).delete()

    # Add new user roles
    for role_uuid in role_uuids:
        user_role = UserSecurityRole(
            user_id=user_id,
            role_id=role_uuid,
            granted_by=current_user_uuid,
        )
        db.add(user_role)

    db.commit()

    # Audit log role assignment
    # One query (the ids were all checked to exist above).
    names_by_id: Dict[Any, str] = {
        row.id: row.name
        for row in db.query(SecurityRole).filter(SecurityRole.id.in_(role_uuids))
    }
    role_names = [names_by_id.get(role_uuid) for role_uuid in role_uuids]
    AuditService.log(
        db=db,
        user_id=current_user_uuid,
        username=current_user,
        action_type=ActionType.UPDATE,
        entity_type=EntityType.USER,
        entity_id=str(user_id),
        entity_name=user.userid,
        description=f"Security roles updated for user {user.userid} by {current_user}",
        details={"roles": role_names, "role_ids": [str(r) for r in role_uuids]},
    )

    return UserRolesResponse(user_id=user_id, role_ids=request.role_ids)
